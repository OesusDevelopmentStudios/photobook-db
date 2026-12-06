# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.services.search import (
    parse_query,
    renamed_in_term,
    term_text,
    without_namespace_in_term,
    without_tag_in_term,
)
from photobook_db.services.tags import TagName

NAMESPACES = {"general", "category", "author", "rating", "character"}
PRIVATE = TagName("rating", "private")


@pytest.mark.parametrize(
    "term",
    [
        "rating:private",
        "rating:private|restricted",
        "category:photo,rating:private",
        "category:(photo|artwork),-rating:private",
        "(category:photo,author:anon)|category:artwork",
        "general:beach|-(rating:private|restricted)",
        "(category:photo|category:artwork)|general:beach",
        "character:*",
        "author:an*",
        "year:2024",
        "date:2024-05-01..2024-06-30,general:beach",  # a prefix applies to the values after it
    ],
)
def test_text_parses_back_to_the_same_term(term: str) -> None:
    [tree] = parse_query(term, NAMESPACES).operands

    assert parse_query(term_text(tree), NAMESPACES).operands == (tree,)


@pytest.mark.parametrize(
    "term, renamed",
    [
        ("rating:private", "rating:secret"),
        ("rating:private|restricted", "rating:secret|rating:restricted"),
        ("rating:secret|private", "rating:secret"),  # the two became one
        ("category:photo,-rating:private", "category:photo,-rating:secret"),
        ("rating:public|restricted", "rating:public|restricted"),  # not named: kept as written
        ("rating:pu*", "rating:pu*"),  # a pattern, not the tag
    ],
)
def test_rename_replaces_the_tag(term: str, renamed: str) -> None:
    assert renamed_in_term(term, PRIVATE, TagName("rating", "secret"), NAMESPACES) == renamed


def test_rename_can_change_the_namespace() -> None:
    assert renamed_in_term(
        "general:draft|rating:private", TagName("general", "draft"), PRIVATE, NAMESPACES
    ) == "rating:private"


@pytest.mark.parametrize(
    "term, remaining",
    [
        ("rating:private", None),
        ("rating:private|restricted", "rating:restricted"),
        ("rating:(private|restricted),category:photo", "rating:restricted,category:photo"),
        ("category:photo,rating:private", None),
        ("category:photo,-rating:private", "category:photo"),
        ("category:photo,-(rating:private,general:beach)", "category:photo"),
        ("category:photo,-rating:(private|restricted)", "category:photo,-rating:restricted"),
        ("general:beach|-rating:private", "general:beach|-rating:private"),  # matches everything, still
        ("rating:private|-general:beach", "(-general:beach)"),  # no leading '-': stored terms refuse it
        ("character:*", "character:*"),
        ("rating:public", "rating:public"),
    ],
)
def test_a_deleted_tag_is_read_as_one_no_item_has(term: str, remaining: str | None) -> None:
    assert without_tag_in_term(term, PRIVATE, NAMESPACES) == remaining


@pytest.mark.parametrize(
    "term, remaining",
    [
        ("character:*", None),  # patterns go with the namespace, unlike with a deleted tag
        ("character:hero", None),
        ("character:hero|rating:private", "rating:private"),
        ("category:photo,character:hero*", None),
        ("rating:private,-character:hero", "rating:private"),
        ("rating:private|public", "rating:private|public"),  # not named: kept as written
    ],
)
def test_a_removed_namespace_takes_its_tags_and_patterns_out_of_terms(term: str, remaining: str | None) -> None:
    assert without_namespace_in_term(term, "character", NAMESPACES) == remaining
