# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import io
import os
import tempfile
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps

from photobook_db.utils import image_limits  # noqa: F401  (allows the large JPEGs the importer accepts)
from photobook_db.utils.problems import Problem

# Modes WebP can store as they are; others (CMYK, 16-bit, palette...) are converted first.
_WEBP_MODES = {"RGB", "RGBA"}


def upright_image_fitting(source: Path | BinaryIO, size: int) -> Image.Image:
    """Decodes the whole image, so damaged image data is found here: raises 415."""
    try:
        with Image.open(source) as image:
            image.draft("RGB", (size, size))  # JPEG decodes straight at a reduced size: much faster
            upright = ImageOps.exif_transpose(image)  # also reads the whole image (first frame if animated)
            upright.thumbnail((size, size))
            return upright if upright.mode in _WEBP_MODES else upright.convert(_webp_mode(upright))
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise Problem(
            415, "unsupported_media_type", "Not a supported image", "The image data is damaged."
        ) from None


def webp(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="WEBP", quality=quality)
    return buffer.getvalue()


def write_atomically(path: Path, content: bytes) -> None:
    """Under a name of its own first, so a crash never leaves half a file and two writers at once, e.g. two uploads
    of the same file, do not mix their halves."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, partial = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".partial")
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(content)

        os.replace(partial, path)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise


def _webp_mode(image: Image.Image) -> str:
    has_transparency = "A" in image.getbands() or "transparency" in image.info
    return "RGBA" if has_transparency else "RGB"
