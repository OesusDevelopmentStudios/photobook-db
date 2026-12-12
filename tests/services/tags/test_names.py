# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.services.tags import (
    GENERAL_NAMESPACE,
    TagName,
    normalized_namespace_name,
    normalized_tag_name,
    split_owner,
    split_tag,
)
from photobook_db.utils.problems import Problem

from ...helpers import NAMESPACES


def invalid_tag_problem(name: str) -> Problem:
    with pytest.raises(Problem) as raised:
        normalized_tag_name(name)

    assert (raised.value.status, raised.value.code) == (422, "invalid_tag")
    assert raised.value.extra["tag"] == name  # the client learns which tag was wrong
    return raised.value


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("  summer \t", "summer", id="trims_leading_and_trailing_whitespace"),
        pytest.param("Summer", "summer", id="converts_to_lowercase"),
        pytest.param("ąę", "ąę", id="allows_unicode-ąę"),
        pytest.param("日本", "日本", id="allows_unicode-日本"),
        pytest.param("café", "café", id="allows_unicode-café"),
        # e followed by a combining accent: the same as é as one character
        pytest.param("cafe\u0301", "café", id="treats_both_unicode_forms_of_a_letter_as_the_same"),
        pytest.param("on   the beach", "on_the_beach", id="joins_words_with_one_underscore"),
        pytest.param("sci-fi", "sci-fi", id="allows_minus_inside_a_name"),
        pytest.param("x" * 100, "x" * 100, id="allows_one_hundred_characters"),
    ],
)
def test_normalizes(name: str, expected: str) -> None:
    assert normalized_tag_name(name) == expected


@pytest.mark.parametrize(
    ("name", "detail"),
    [
        *(pytest.param(name, "A tag name cannot contain control characters.", id=f"rejects_control_characters-{index}")
          for index, name in enumerate(["a\x00b", "a\tb", "a\nb", "a\x7fb"])),
        *(pytest.param(name, "A tag name cannot be '.' or '..'.", id=f"rejects_dot_names-{name}")
          for name in [".", "..", " .. "]),
        pytest.param("", "A tag name cannot be empty.", id="rejects_empty_names-empty"),
        pytest.param("   ", "A tag name cannot be empty.", id="rejects_empty_names-spaces"),
    ],
)
def test_rejects_with_a_fixed_detail(name: str, detail: str) -> None:
    assert invalid_tag_problem(name).detail == detail


@pytest.mark.parametrize(
    ("name", "part_of_detail"),
    [
        pytest.param("a/b", "cannot contain", id="rejects_path_separators-slash"),
        pytest.param("a\\b", "cannot contain", id="rejects_path_separators-backslash"),
        *(pytest.param(name, "search operator", id=f"rejects_search_operators-{name}")
          for name in ["a,b", "a|b", "(a", "a)", "sam*"]),
        pytest.param("-summer", "cannot start with '-'", id="rejects_leading_minus"),
        pytest.param("hero@sample_studio", "separates a tag from its owner", id="rejects_the_owner_separator"),
        pytest.param("x" * 101, "at most 100 characters", id="rejects_more_than_one_hundred_characters"),
    ],
)
def test_rejects_and_says_why(name: str, part_of_detail: str) -> None:
    assert part_of_detail in invalid_tag_problem(name).detail


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("author:sample_artist", ("author", "sample_artist"), id="splits_at_an_existing_namespace"),
        pytest.param("summer", (GENERAL_NAMESPACE, "summer"), id="text_without_namespace_is_general"),
        pytest.param("re:zero", (GENERAL_NAMESPACE, "re:zero"), id="unknown_namespace_stays_part_of_a_general_tag"),
        pytest.param("album:trip:paris", ("album", "trip:paris"), id="splits_only_at_the_first_colon"),
        pytest.param("Author:Pol", ("author", "Pol"), id="namespace_prefix_is_case_insensitive"),
    ],
)
def test_split_tag(text: str, expected: tuple[str, str]) -> None:
    assert split_tag(text, NAMESPACES) == expected


def test_tag_is_written_with_its_namespace() -> None:
    assert str(TagName("general", "summer")) == "general:summer"


def test_namespace_name_is_lowercased() -> None:
    assert normalized_namespace_name(" Weather ") == "weather"


@pytest.mark.parametrize(
    ("name", "part_of_message"),
    [
        *(pytest.param(name, "1 to 32 characters", id=f"rejects_invalid_namespace_names-{name[:10] or 'empty'}")
          for name in ["", "with space", "dash-ed", "ünicode", "x" * 33]),
        *(pytest.param(name, "reserved", id=f"rejects_search_field_names_as_namespaces-{name}")
          for name in ["year", "month", "date"]),
    ],
)
def test_rejects_namespace_names(name: str, part_of_message: str) -> None:
    with pytest.raises(Problem) as raised:
        normalized_namespace_name(name)

    assert raised.value.code == "validation_error"
    assert raised.value.extra["errors"][0]["field"] == "name"
    assert part_of_message in raised.value.extra["errors"][0]["message"]


def test_a_tag_is_written_with_its_owner() -> None:
    assert str(TagName("character", "hero", "sample_studio")) == "character:hero@sample_studio"
    assert str(TagName("character", "hero")) == "character:hero"
    assert TagName("character", "hero") != TagName("character", "hero", "sample_studio")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hero@sample_studio", ("hero", "sample_studio")),
        ("hero", ("hero", None)),
        ("hero@", ("hero", "")),  # the name rules refuse it later
        ("a@b@c", ("a", "b@c")),
    ],
)
def test_splits_the_owner_at_the_first_separator(text: str, expected: tuple[str, str | None]) -> None:
    assert split_owner(text) == expected
