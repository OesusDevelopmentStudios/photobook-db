# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What a PNG says beside its pixels, taken over into the same image turned. Pillow reads the results, as the server's
thumbnails and any other program would."""

import io
import struct

import pytest
from PIL import ExifTags, Image, PngImagePlugin

from photobook_db.utils.png_chunks import png_chunks, png_file, with_information_of

RESOLUTION = struct.pack(">IIB", 100, 200, 0)
GAMMA = struct.pack(">I", 45455)


def png(mode: str = "RGB", **options: object) -> bytes:
    output = io.BytesIO()
    Image.new(mode, (4, 2)).save(output, format="PNG", **options)
    return output.getvalue()


def with_chunk(content: bytes, chunk_type: bytes, data: bytes, before: bytes = b"IDAT") -> bytes:
    chunks = png_chunks(content)
    position = [name for name, _data in chunks].index(before)
    return png_file([*chunks[:position], (chunk_type, data), *chunks[position:]])


def names(content: bytes) -> list[bytes]:
    return [name for name, _data in png_chunks(content)]


def test_a_file_read_and_written_again_is_the_same() -> None:
    assert png_file(png_chunks(png())) == png()


def test_takes_over_text_and_exif() -> None:
    text = PngImagePlugin.PngInfo()
    text.add_text("Title", "Beach")
    text.add_itxt("Comment", "Größe")
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "Canon"

    merged = Image.open(io.BytesIO(with_information_of(png(pnginfo=text, exif=exif), png(), sides_swapped=True)))

    merged.load()
    assert merged.text == {"Title": "Beach", "Comment": "Größe"}
    assert merged.getexif()[ExifTags.Base.Make] == "Canon"


def test_takes_over_what_stands_after_the_pixels() -> None:
    original = with_chunk(png(), b"tEXt", b"Title\x00Beach", before=b"IEND")

    assert (b"tEXt", b"Title\x00Beach") in png_chunks(with_information_of(original, png(), sides_swapped=False))


def test_colours_are_described_before_the_palette() -> None:
    original = with_chunk(png("P"), b"gAMA", GAMMA, before=b"PLTE")

    merged = names(with_information_of(original, png("P"), sides_swapped=False))

    assert merged == [b"IHDR", b"gAMA", b"PLTE", b"IDAT", b"IEND"]


def test_the_resolutions_of_the_sides_are_swapped_with_them() -> None:
    original = with_chunk(png(), b"pHYs", RESOLUTION)

    quarter = dict(png_chunks(with_information_of(original, png(), sides_swapped=True)))
    half = dict(png_chunks(with_information_of(original, png(), sides_swapped=False)))

    assert struct.unpack(">IIB", quarter[b"pHYs"]) == (200, 100, 0)
    assert half[b"pHYs"] == RESOLUTION


# A signature or an index of the old image data would be wrong for the turned one: PNG marks such chunks.
def test_leaves_out_what_belongs_to_the_old_pixels() -> None:
    original = with_chunk(png(), b"iDOT", bytes(28))

    assert b"iDOT" not in names(with_information_of(original, png(), sides_swapped=False))


def test_nothing_is_there_twice() -> None:
    content = with_chunk(png(), b"iCCP", b"profile")

    assert names(with_information_of(content, content, sides_swapped=False)).count(b"iCCP") == 1


@pytest.mark.parametrize("content", [b"", b"GIF89a", png()[:-20], png()[:12]], ids=["empty", "a GIF", "cut", "bare"])
def test_a_damaged_file_is_a_value_error(content: bytes) -> None:
    with pytest.raises(ValueError):
        png_chunks(content)
