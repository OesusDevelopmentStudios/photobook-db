# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import io
import struct

from PIL import Image

from photobook_db.services.access import Restrictions
from photobook_db.services.media._records import MediaRecord
from photobook_db.services.media._service import MediaService
from photobook_db.services.previews import PreviewsService
from photobook_db.services.storage import StorageService
from photobook_db.utils import image_limits  # noqa: F401  (allows the large JPEGs the importer accepts)
from photobook_db.utils.exif_orientation import read_orientation, turned_orientation, with_orientation
from photobook_db.utils.png_chunks import png_chunks, with_information_of
from photobook_db.utils.problems import Problem

ROTATIONS = (90, 180, 270)  # clockwise degrees

# The desktop app applies the EXIF orientation of JPEG and TIFF only; PNG and BMP are lossless, except
# for the files _check_nothing_is_lost() finds.
_ORIENTATION_TAG_TYPES = {"image/jpeg", "image/tiff"}
_PIXEL_TYPES = {"image/png": "PNG", "image/bmp": "BMP"}

# Pillow's turns are counter-clockwise.
_TRANSPOSE_CLOCKWISE = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}

_GREY = 0  # a PNG's colour type


class RotationService:
    def __init__(self, media: MediaService, storage: StorageService, previews: PreviewsService) -> None:
        self._media = media
        self._storage = storage
        self._previews = previews

    def can_rotate(self, media_id: int, restrictions: Restrictions) -> bool:
        """Whether rotate() takes the file. Raises 404 not_found, also for an item the user is restricted from."""
        with self._storage.changing_files():  # not while the file moves
            record = self._media.get_visible_media(media_id, restrictions)
            if record.mime_type not in _ORIENTATION_TAG_TYPES | _PIXEL_TYPES.keys():
                return False

            content = self._storage.absolute_path(record.storage_path).read_bytes()

        try:
            if record.mime_type in _PIXEL_TYPES:
                _check_nothing_is_lost(content, record.mime_type)
            else:
                _turned_file(content, record.mime_type, 90)  # quick: only the tag changes
        except Problem:
            return False

        return True

    def rotate(self, media_id: int, clockwise_degrees: int, restrictions: Restrictions) -> MediaRecord:
        """Clockwise from how it is shown now. Raises 404 not_found, also for an image the user is restricted from, and
        422 rotation_not_supported for a file that cannot be turned without losing something."""
        if clockwise_degrees not in ROTATIONS:
            raise ValueError(f"Not a quarter turn: {clockwise_degrees}")

        # Read and written under the storage's lock: another turn, or a move after a tag change, waits.
        with self._storage.changing_files():
            record = self._media.get_visible_media(media_id, restrictions)
            file_path = self._storage.absolute_path(record.storage_path)
            original = file_path.read_bytes()
            content = _turned_file(original, record.mime_type, clockwise_degrees)
            self._storage.replace_library_file(record.storage_path, content)

            quarter_turn = clockwise_degrees != 180
            width, height = (record.height, record.width) if quarter_turn else (record.width, record.height)
            try:
                self._previews.create_thumbnails(file_path, record.sha256, record.revision + 1)
                changed = self._media.record_file_change(media_id, width, height, len(content))
            except BaseException:  # the file as its record says, or turning again would turn it twice
                self._storage.replace_library_file(record.storage_path, original)
                self._previews.delete_thumbnails(record.sha256, record.revision + 1)
                raise

            self._previews.delete_thumbnails(record.sha256, record.revision)
            return changed


def _turned_file(content: bytes, mime_type: str, clockwise_degrees: int) -> bytes:
    if mime_type in _ORIENTATION_TAG_TYPES:
        try:
            return with_orientation(content, turned_orientation(read_orientation(content), clockwise_degrees))
        except ValueError:
            raise _not_supported("Its EXIF data cannot be changed.") from None

    if mime_type in _PIXEL_TYPES:
        _check_nothing_is_lost(content, mime_type)
        return _turned_pixels(content, _PIXEL_TYPES[mime_type], clockwise_degrees)

    raise _not_supported("This type of image cannot be turned without losing quality.")


def _check_nothing_is_lost(content: bytes, mime_type: str) -> None:
    """Raises 422 rotation_not_supported for what Pillow would not write again as it was."""
    if mime_type == "image/png":
        lost = _lost_of_png(content)
    else:
        with Image.open(io.BytesIO(content)) as image:
            lost = "Its transparency would be lost." if image.mode == "RGBA" else None

    if lost is not None:
        raise _not_supported(lost)


def _lost_of_png(content: bytes) -> str | None:
    try:
        chunks = dict(png_chunks(content))
        bit_depth, colour_type = struct.unpack_from(">BB", chunks[b"IHDR"], 8)
    except (ValueError, KeyError, struct.error):
        return "The file is damaged."

    if b"acTL" in chunks:
        return "Its animation would be lost."

    if bit_depth == 16 and colour_type != _GREY:
        return "Its 16-bit colours would be lost."

    if bit_depth < 8 and colour_type == _GREY and b"tRNS" in chunks:  # written with 8 bits, but not that shade
        return "Its transparency would be lost."

    return None


def _turned_pixels(content: bytes, image_format: str, clockwise_degrees: int) -> bytes:
    output = io.BytesIO()
    with Image.open(io.BytesIO(content)) as image:
        dpi = image.info.get("dpi")
        turned = image.transpose(_TRANSPOSE_CLOCKWISE[clockwise_degrees])

    quarter_turn = clockwise_degrees != 180
    if image_format == "PNG":
        turned.save(output, format=image_format)
        return with_information_of(content, output.getvalue(), sides_swapped=quarter_turn)

    # Pillow writes the resolution only if told to.
    options = {"dpi": dpi[::-1] if quarter_turn else dpi} if dpi else {}
    turned.save(output, format=image_format, **options)
    return output.getvalue()


def _not_supported(detail: str) -> Problem:
    return Problem(422, "rotation_not_supported", "The image cannot be turned", detail)
