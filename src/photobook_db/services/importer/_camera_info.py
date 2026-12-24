# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from dataclasses import dataclass

from PIL import ExifTags, Image

_MAX_LENGTH = 200


@dataclass(frozen=True)
class CameraInfo:
    """What an image's file says about its making; None where it says nothing."""

    camera_make: str | None = None
    camera_model: str | None = None
    software: str | None = None  # an editor's or a drawing program's name, or a phone's firmware


def camera_info(image: Image.Image, exif: Image.Exif) -> CameraInfo:
    software = _text(exif.get(ExifTags.Base.Software))
    if software is None and image.format == "PNG":  # drawing programs name themselves in the PNG's own text
        software = _text(image.info.get("Software"))

    return CameraInfo(_text(exif.get(ExifTags.Base.Make)), _text(exif.get(ExifTags.Base.Model)), software)


def _text(value: object) -> str | None:
    """On one line; cameras fill their fields up with spaces or NULs."""
    if not isinstance(value, str):
        return None

    printable = "".join(character if character.isprintable() else " " for character in value.split("\x00")[0])
    return " ".join(printable.split())[:_MAX_LENGTH] or None
