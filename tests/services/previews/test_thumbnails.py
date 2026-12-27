# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import os
from pathlib import Path

import pytest
from PIL import ExifTags, Image

from photobook_db.services.previews import PreviewsService, _pictures
from photobook_db.utils.problems import Problem
from photobook_db.services.video_probe import VideoProbe

SHA256 = "ab12" + "0" * 60


@pytest.fixture
def thumbnails(tmp_path: Path) -> PreviewsService:
    return PreviewsService(tmp_path / "thumbnails", VideoProbe())


def write_image(
    path: Path, size: tuple[int, int], mode: str = "RGB", image_format: str = "PNG", **options: object
) -> Path:
    Image.new(mode, size).save(path, format=image_format, **options)
    return path


def thumbnail(thumbnails: PreviewsService, size: int) -> Image.Image:
    with Image.open(thumbnails.thumbnail_path(SHA256, size)) as image:
        image.load()
        return image


def test_makes_both_sizes_with_the_longest_side_limited(thumbnails: PreviewsService, tmp_path: Path) -> None:
    thumbnails.create_thumbnails(write_image(tmp_path / "wide.png", (3000, 2000)), SHA256)

    assert thumbnail(thumbnails, 1024).size == (1024, 683)
    assert thumbnail(thumbnails, 256).size == (256, 171)
    assert thumbnail(thumbnails, 256).format == "WEBP"


def test_does_not_enlarge_small_images(thumbnails: PreviewsService, tmp_path: Path) -> None:
    thumbnails.create_thumbnails(write_image(tmp_path / "small.png", (100, 50)), SHA256)

    assert thumbnail(thumbnails, 1024).size == (100, 50)


def test_turns_sideways_photos_upright(thumbnails: PreviewsService, tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6  # stored sideways, shown turned by 90°
    photo = write_image(tmp_path / "photo.jpg", (400, 300), image_format="JPEG", exif=exif)

    thumbnails.create_thumbnails(photo, SHA256)

    assert thumbnail(thumbnails, 256).size == (192, 256)


def test_keeps_transparency(thumbnails: PreviewsService, tmp_path: Path) -> None:
    thumbnails.create_thumbnails(write_image(tmp_path / "logo.png", (64, 64), mode="RGBA"), SHA256)

    assert thumbnail(thumbnails, 256).mode == "RGBA"


def test_converts_print_colours(thumbnails: PreviewsService, tmp_path: Path) -> None:
    print_image = write_image(tmp_path / "print.jpg", (64, 64), mode="CMYK", image_format="JPEG")

    thumbnails.create_thumbnails(print_image, SHA256)

    assert thumbnail(thumbnails, 256).mode == "RGB"


@pytest.mark.parametrize(
    ("mode", "image_format", "dark", "bright", "shown"),
    [
        ("I;16", "PNG", 0x4000, 0xC000, (64, 192)),
        ("I;16", "TIFF", 0x4000, 0xC000, (64, 192)),
        ("I;16B", "TIFF", 0x4000, 0xC000, (64, 192)),
        ("F", "TIFF", 0.25, 0.75, (64, 191)),
        ("F", "TIFF", 50.0, 200.0, (64, 255)),  # brighter than 1: up to its own brightest
        ("F", "TIFF", 0.5, float("inf"), (127, 255)),
        ("I", "TIFF", 10_000, 40_000, (64, 255)),
        ("I", "TIFF", -1000, -500, (0, 127)),
    ],
)
def test_keeps_the_shades_of_deep_grey_images(
    thumbnails: PreviewsService,
    tmp_path: Path,
    mode: str,
    image_format: str,
    dark: float,
    bright: float,
    shown: tuple[int, int],
) -> None:
    picture = Image.new("I" if mode.startswith("I;16") else mode, (64, 64), dark)
    picture.paste(bright, (32, 0, 64, 64))
    picture.convert(mode).save(tmp_path / "deep", format=image_format)

    thumbnails.create_thumbnails(tmp_path / "deep", SHA256)

    small = thumbnail(thumbnails, 256)
    assert (small.getpixel((8, 32))[0], small.getpixel((56, 32))[0]) == pytest.approx(shown, abs=2)


def test_makes_large_deep_grey_images_smaller(thumbnails: PreviewsService, tmp_path: Path) -> None:
    thumbnails.create_thumbnails(write_image(tmp_path / "large.png", (5000, 4000), mode="I;16"), SHA256)

    assert thumbnail(thumbnails, 1024).size == (1024, 819)


def test_a_transparent_shade_of_a_deep_grey_image_hides_no_other(thumbnails: PreviewsService, tmp_path: Path) -> None:
    Image.new("I;16", (64, 64), 500).save(tmp_path / "keyed.png", transparency=1)  # 500 is 1 in 8 bits

    thumbnails.create_thumbnails(tmp_path / "keyed.png", SHA256)

    assert thumbnail(thumbnails, 256).mode == "RGB"


def test_uses_the_first_frame_of_an_animation(thumbnails: PreviewsService, tmp_path: Path) -> None:
    frames = [Image.new("RGB", (64, 48), colour) for colour in ("red", "blue")]
    animation = tmp_path / "waves.gif"
    frames[0].save(animation, save_all=True, append_images=frames[1:])

    thumbnails.create_thumbnails(animation, SHA256)

    assert thumbnail(thumbnails, 256).size == (64, 48)


def test_damaged_image_data_is_refused(thumbnails: PreviewsService, tmp_path: Path) -> None:
    whole = write_image(tmp_path / "whole.jpg", (400, 300), image_format="JPEG")
    damaged = tmp_path / "damaged.jpg"
    damaged.write_bytes(whole.read_bytes()[:400])  # the header is fine, the picture is cut off

    with pytest.raises(Problem) as raised:
        thumbnails.create_thumbnails(damaged, SHA256)

    assert (raised.value.status, raised.value.detail) == (415, "The image data is damaged.")


def test_stores_thumbnails_by_size_and_hash(thumbnails: PreviewsService, tmp_path: Path) -> None:
    path = thumbnails.thumbnail_path(SHA256, 256)

    assert path == tmp_path / "thumbnails" / "256" / "ab" / f"{SHA256}.webp"


def test_a_missing_thumbnail_is_made_again(thumbnails: PreviewsService, tmp_path: Path) -> None:
    source = write_image(tmp_path / "image.png", (300, 200))
    thumbnails.create_thumbnails(source, SHA256)
    thumbnails.delete_thumbnails(SHA256)

    assert thumbnails.thumbnail_file(source, SHA256, 256) == thumbnails.thumbnail_path(SHA256, 256)
    assert thumbnail(thumbnails, 256).size == (256, 171)


def test_an_existing_thumbnail_is_kept(thumbnails: PreviewsService, tmp_path: Path) -> None:
    source = write_image(tmp_path / "image.png", (300, 200))
    thumbnails.create_thumbnails(source, SHA256)
    source.unlink()

    assert thumbnails.thumbnail_file(source, SHA256, 1024).exists()


def test_refuses_unknown_sizes(thumbnails: PreviewsService) -> None:
    with pytest.raises(ValueError):
        thumbnails.thumbnail_path(SHA256, 512)


def test_leaves_no_partial_files(thumbnails: PreviewsService, tmp_path: Path) -> None:
    thumbnails.create_thumbnails(write_image(tmp_path / "image.png", (300, 200)), SHA256)

    assert list((tmp_path / "thumbnails").rglob("*.partial")) == []


def test_two_writers_of_one_thumbnail_at_once_do_not_mix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "thumbnail.webp"
    replace = os.replace

    def another_writer_first(source: str, destination: Path) -> None:
        monkeypatch.setattr(_pictures.os, "replace", replace)
        _pictures.write_atomically(target, b"second")
        replace(source, destination)

    monkeypatch.setattr(_pictures.os, "replace", another_writer_first)

    _pictures.write_atomically(target, b"first")

    assert target.read_bytes() == b"first"
    assert list(tmp_path.iterdir()) == [target]


def test_keeps_each_revision_apart(thumbnails: PreviewsService, tmp_path: Path) -> None:
    thumbnails.create_thumbnails(write_image(tmp_path / "wide.png", (300, 200)), SHA256)
    thumbnails.create_thumbnails(write_image(tmp_path / "tall.png", (200, 300)), SHA256, revision=1)

    thumbnails.delete_thumbnails(SHA256, revision=0)

    assert not thumbnails.thumbnail_path(SHA256, 256).exists()
    with Image.open(thumbnails.thumbnail_path(SHA256, 256, revision=1)) as turned:
        assert turned.size == (171, 256)


def test_deletes_both_sizes(thumbnails: PreviewsService, tmp_path: Path) -> None:
    thumbnails.create_thumbnails(write_image(tmp_path / "image.png", (300, 200)), SHA256)

    thumbnails.delete_thumbnails(SHA256)

    assert not thumbnails.thumbnail_path(SHA256, 256).exists()
    assert not thumbnails.thumbnail_path(SHA256, 1024).exists()
