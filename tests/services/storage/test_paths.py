# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime
from pathlib import PurePosixPath

import pytest

from photobook_db.services.storage import (
    DEFAULT_PATH_TEMPLATE,
    PathTemplate,
    file_name,
    folder_name,
    folder_path,
    parse_path_template,
)
from photobook_db.utils.problems import Problem

from ...helpers import NAMESPACES

TAKEN_AT = datetime(2025, 7, 14, 18, 30)
SHA256 = "3fa2b1c9" + "0" * 56


def template(text: str) -> PathTemplate:
    return parse_path_template(text, NAMESPACES)


def template_problem(text: str) -> str:
    with pytest.raises(Problem) as raised:
        template(text)

    assert (raised.value.status, raised.value.code) == (422, "validation_error")
    error = raised.value.extra["errors"][0]
    assert error["field"] == "path_template"
    return error["message"]


def test_default_template_uses_category_and_author() -> None:
    assert template(DEFAULT_PATH_TEMPLATE).namespaces == {"category", "author"}


@pytest.mark.parametrize(
    ("text", "tags", "taken_at", "expected"),
    [
        pytest.param(
            "photos/{year}-{month}", {}, TAKEN_AT, "photos/2025-07", id="folder_can_mix_placeholders_and_fixed_text"
        ),
        pytest.param("", {}, TAKEN_AT, ".", id="empty_template_stores_files_in_the_library_folder"),
        pytest.param(
            DEFAULT_PATH_TEMPLATE, {"category": ["artwork"], "author": ["sample_artist"]}, TAKEN_AT,
            "artwork/sample_artist/2025", id="folder_is_the_tag_name",
        ),
        pytest.param(
            DEFAULT_PATH_TEMPLATE, {"category": ["photo"]}, TAKEN_AT, "photo/_unknown/2025",
            id="missing_tag_gives_unknown_folder",
        ),
        pytest.param(
            DEFAULT_PATH_TEMPLATE, {"category": ["artwork"], "author": ["first_artist", "second_artist"]}, TAKEN_AT,
            "artwork/_various/2025", id="several_tags_give_various_folder",
        ),
        pytest.param("{month}", {}, datetime(2025, 3, 1), "03", id="month_has_two_digits"),
    ],
)
def test_folder_path(text: str, tags: dict[str, list[str]], taken_at: datetime, expected: str) -> None:
    assert folder_path(template(text), tags, taken_at) == PurePosixPath(expected)


def test_rejects_unknown_placeholders_and_names_the_allowed_ones() -> None:
    message = template_problem("{category}/{weather}")

    assert message.startswith("Unknown placeholder {weather}: use {")
    assert message.endswith("{year} or {month}")


@pytest.mark.parametrize("text", ["{category}//{year}", "/{category}", "{category}/", "./{year}", "{year}/.."])
def test_rejects_empty_and_dot_folders(text: str) -> None:
    assert "cannot be empty, '.' or '..'" in template_problem(text)


@pytest.mark.parametrize("text", ["{category}\\{year}", "{year}}", "a{b", "{year}\t"])
def test_rejects_characters_that_do_not_belong_in_a_path(text: str) -> None:
    message = template_problem(text)

    assert "cannot contain" in message or "Unknown placeholder" in message


def test_leading_dot_becomes_underscore() -> None:
    assert folder_name(".hidden") == "_hidden"


def test_folder_name_is_cut_to_100_bytes_between_characters() -> None:
    name = "a" * 99 + "ą"  # 'ą' takes two bytes, so it does not fit

    assert folder_name(name) == "a" * 99
    assert len(folder_name("b" * 150).encode()) == 100


@pytest.mark.parametrize(
    ("original", "extension", "expected"),
    [
        pytest.param(
            "IMG_2041.JPG", "jpg", "IMG_2041_3fa2b1c9.jpg", id="file_name_is_stem_hash_and_detected_extension"
        ),
        pytest.param("scan", "png", "scan_3fa2b1c9.png", id="file_without_extension_gets_one"),
        *(pytest.param(original, "jpg", "beach_3fa2b1c9.jpg", id=f"only_the_last_part_of_a_path_counts-{original}")
          for original in ["C:\\photos\\beach.jpg", "/home/user/beach.jpg", "../beach.jpg"]),
        pytest.param(".beach.jpg", "jpg", "beach_3fa2b1c9.jpg", id="hidden_file_name_is_not_hidden_in_the_library-1"),
        pytest.param(".jpg", "jpg", "jpg_3fa2b1c9.jpg", id="hidden_file_name_is_not_hidden_in_the_library-2"),
        pytest.param("bad\nname.jpg", "jpg", "bad_name_3fa2b1c9.jpg", id="control_characters_become_underscores"),
        *(pytest.param(original, "png", "media_3fa2b1c9.png", id=f"empty_stem_gets_a_fallback_name-{original}")
          for original in ["", "...", "  .png"]),
    ],
)
def test_file_name(original: str, extension: str, expected: str) -> None:
    assert file_name(original, SHA256, extension) == expected


def test_long_stem_is_cut_to_200_bytes() -> None:
    name = file_name("x" * 300 + ".jpg", SHA256, "jpg")

    assert name == "x" * 200 + "_3fa2b1c9.jpg"
    assert len(name.encode()) <= 255
