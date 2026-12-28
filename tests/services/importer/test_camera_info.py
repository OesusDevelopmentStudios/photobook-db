# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The camera and the software an image's file names, read from files made here."""

from pathlib import Path

import pytest
from PIL import ExifTags, Image, PngImagePlugin

from photobook_db.services.importer import CameraInfo, inspect_image
from photobook_db.services.importer._camera_info import camera_info


def camera_of(
    path: Path,
    image_format: str = "JPEG",
    make: str | None = None,
    model: str | None = None,
    software: str | None = None,
    png_software: str | None = None,
) -> CameraInfo:
    exif = Image.Exif()
    for tag, value in (
        (ExifTags.Base.Make, make), (ExifTags.Base.Model, model), (ExifTags.Base.Software, software)
    ):
        if value is not None:
            exif[tag] = value

    options: dict[str, object] = {"exif": exif}
    if png_software is not None:
        options["pnginfo"] = PngImagePlugin.PngInfo()
        options["pnginfo"].add_text("Software", png_software)

    Image.new("RGB", (8, 8)).save(path, format=image_format, **options)
    return inspect_image(path).camera


@pytest.mark.parametrize("image_format", ["JPEG", "PNG", "WEBP", "TIFF"])
def test_reads_the_camera_and_the_software(tmp_path: Path, image_format: str) -> None:
    camera = camera_of(tmp_path / "image", image_format, "Canon", "Canon EOS 6D", "Sample Editor 6.7")

    assert camera == CameraInfo("Canon", "Canon EOS 6D", "Sample Editor 6.7")


def test_an_image_may_name_neither(tmp_path: Path) -> None:
    assert camera_of(tmp_path / "image") == CameraInfo(None, None, None)


def test_a_png_may_name_its_software_in_its_text(tmp_path: Path) -> None:
    assert camera_of(tmp_path / "drawing", "PNG", png_software="Sample Studio") == CameraInfo(software="Sample Studio")
    both = camera_of(tmp_path / "edited", "PNG", software="Sample Editor", png_software="Sample Studio")
    assert both.software == "Sample Editor"


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("Sample   ", "Sample"),
        ("Sample\x00\x00rest", "Sample"),
        ("Sample\r\nEditor\t2", "Sample Editor 2"),
        ("Sample\x07Editor", "Sample Editor"),
        ("    ", None),
        ("x" * 500, "x" * 200),
    ],
)
def test_tidies_what_cameras_write(tmp_path: Path, written: str, read: str | None) -> None:
    assert camera_of(tmp_path / "image", model=written).camera_model == read


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("Café 🎨".encode(), "Café 🎨"),
        ("Café 2".encode("latin-1"), "Café 2"),
        ("Café".encode() + b"\x00\xff", "Café"),
    ],
    ids=["utf-8", "latin-1", "something else behind a NUL"],
)
def test_reads_text_beyond_ascii(tmp_path: Path, written: bytes, read: str) -> None:
    exif = Image.Exif()
    for tag in (ExifTags.Base.Make, ExifTags.Base.Model, ExifTags.Base.Software):
        exif[tag] = written

    Image.new("RGB", (8, 8)).save(tmp_path / "image", "JPEG", exif=exif)

    with Image.open(tmp_path / "image") as image:
        assert camera_info(image, image.getexif()) == CameraInfo(read, read, read)


def test_a_pngs_own_text_is_taken_as_it_is(tmp_path: Path) -> None:
    assert camera_of(tmp_path / "drawing", "PNG", png_software="Café 🎨").software == "Café 🎨"


def test_a_field_that_is_no_text_counts_as_missing() -> None:
    exif = Image.Exif()
    exif[ExifTags.Base.Model] = 7

    assert camera_info(Image.new("RGB", (8, 8)), exif) == CameraInfo()
