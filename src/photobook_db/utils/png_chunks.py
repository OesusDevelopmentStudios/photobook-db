# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The parts ("chunks") a PNG file is made of. Pillow writes only some of them again: text, EXIF data and the gamma
would be lost."""

import struct
import zlib

Chunk = tuple[bytes, bytes]  # its type and its data

_PNG_START = b"\x89PNG\r\n\x1a\n"
_PIXEL_CHUNKS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}
# What the colours mean and when they were changed. Unlike the text, these are not marked as safe to copy, but turning
# the pixels leaves them right. PNG wants them before the palette.
_COLOUR_CHUNKS = {b"cHRM", b"cICP", b"cLLI", b"gAMA", b"iCCP", b"mDCV", b"sBIT", b"sRGB", b"tIME"}


def png_chunks(content: bytes) -> list[Chunk]:
    """Raises ValueError for a file that is not a PNG or is cut off."""
    if not content.startswith(_PNG_START):
        raise ValueError("Not a PNG file")

    chunks: list[Chunk] = []
    offset = len(_PNG_START)
    while not chunks or chunks[-1][0] != b"IEND":
        if offset + 12 > len(content):
            raise ValueError("The PNG file is cut off")

        length, chunk_type = struct.unpack_from(">I4s", content, offset)
        end = offset + 8 + length
        if end + 4 > len(content):  # its checksum follows
            raise ValueError("The PNG file is cut off")

        chunks.append((chunk_type, content[offset + 8:end]))
        offset = end + 4

    return chunks


def png_file(chunks: list[Chunk]) -> bytes:
    parts = [_PNG_START]
    for chunk_type, data in chunks:
        parts += [struct.pack(">I4s", len(data), chunk_type), data, struct.pack(">I", zlib.crc32(chunk_type + data))]

    return b"".join(parts)


def with_information_of(original: bytes, turned: bytes, sides_swapped: bool) -> bytes:
    """The PNG `turned` with everything `original` says beside its pixels, except what only fits the old ones."""
    colours: list[Chunk] = []
    others: list[Chunk] = []
    for chunk_type, data in png_chunks(original):
        if chunk_type in _COLOUR_CHUNKS:
            colours.append((chunk_type, data))
        elif chunk_type not in _PIXEL_CHUNKS and _is_safe_to_copy(chunk_type):
            if chunk_type == b"pHYs" and sides_swapped and len(data) == 9:  # pixels per unit: across, then down
                data = data[4:8] + data[:4] + data[8:]

            others.append((chunk_type, data))

    header, *pixels = [chunk for chunk in png_chunks(turned) if chunk[0] in _PIXEL_CHUNKS]
    first_data = [chunk_type for chunk_type, _data in pixels].index(b"IDAT")
    return png_file([header, *colours, *pixels[:first_data], *others, *pixels[first_data:]])


def _is_safe_to_copy(chunk_type: bytes) -> bool:
    """PNG's mark for a chunk that stays right when the pixels change: a small fourth letter."""
    return chunk_type[3:4].islower()


__all__ = ["png_chunks", "png_file", "with_information_of"]
