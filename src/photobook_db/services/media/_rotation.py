# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import io

from PIL import Image

from photobook_db.services.access import Restrictions
from photobook_db.services.media._records import MediaRecord
from photobook_db.services.media._service import MediaService
from photobook_db.services.previews import PreviewsService
from photobook_db.services.storage import StorageService
from photobook_db.utils import image_limits  # noqa: F401  (allows the large JPEGs the importer accepts)
from photobook_db.utils.exif_orientation import read_orientation, turned_orientation, with_orientation
from photobook_db.utils.problems import Problem

ROTATIONS = (90, 180, 270)  # clockwise degrees

# The desktop app applies the EXIF orientation of JPEG and TIFF only; PNG and BMP are lossless.
_ORIENTATION_TAG_TYPES = {"image/jpeg", "image/tiff"}
_PIXEL_TYPES = {"image/png": "PNG", "image/bmp": "BMP"}

# Pillow's turns are counter-clockwise.
_TRANSPOSE_CLOCKWISE = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}

_KEPT_INFO = ("icc_profile", "dpi", "transparency")


class RotationService:
    def __init__(self, media: MediaService, storage: StorageService, previews: PreviewsService) -> None:
        self._media = media
        self._storage = storage
        self._previews = previews

    def rotate(self, media_id: int, clockwise_degrees: int, restrictions: Restrictions) -> MediaRecord:
        """Clockwise from how it is shown now. Raises 404 not_found, also for an image the user is restricted from, and
        422 rotation_not_supported for a type that cannot be turned without losing quality."""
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
        return _turned_pixels(content, _PIXEL_TYPES[mime_type], clockwise_degrees)

    raise _not_supported("This type of image cannot be turned without losing quality.")


def _turned_pixels(content: bytes, image_format: str, clockwise_degrees: int) -> bytes:
    with Image.open(io.BytesIO(content)) as image:
        kept = {key: image.info[key] for key in _KEPT_INFO if key in image.info}
        turned = image.transpose(_TRANSPOSE_CLOCKWISE[clockwise_degrees])

    output = io.BytesIO()
    turned.save(output, format=image_format, **kept)
    return output.getvalue()


def _not_supported(detail: str) -> Problem:
    return Problem(422, "rotation_not_supported", "The image cannot be turned", detail)
