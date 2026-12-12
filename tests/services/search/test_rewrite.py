# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.services.search import (
    parse_query,
    renamed_in_term,
    replaced_in_term,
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
        "character:hero@sample_studio",
        "character:(hero@studio_a|villain),-general:kid@studio_b",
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


HERO = TagName("character", "hero")
HERO_A = TagName("character", "hero", "studio_a")
HERO_B = TagName("character", "hero", "studio_b")
VILLAIN = TagName("character", "villain")
VILLAIN_A = TagName("character", "villain", "studio_a")


@pytest.mark.parametrize(
    ("term", "old_tag", "new_tag", "namesakes_remain", "renamed"),
    [
        pytest.param("character:hero", HERO, HERO_B, True, "character:hero", id="still_names_it_with_an_owner"),
        pytest.param("character:hero", HERO, VILLAIN, True, "character:hero|character:villain", id="keeps_the_others"),
        pytest.param("character:hero", HERO, VILLAIN, False, "character:villain", id="none_left"),
        pytest.param(
            "character:hero", HERO_A, VILLAIN_A, True, "character:hero|character:villain@studio_a", id="an_owners_tag"
        ),
        pytest.param(
            "character:hero@studio_a", HERO_A, VILLAIN_A, True, "character:villain@studio_a", id="exactly_that_one"
        ),
        pytest.param("character:hero@studio_b", HERO_A, VILLAIN_A, True, "character:hero@studio_b", id="another_owner"),
    ],
)
def test_a_name_without_owner_keeps_naming_its_namesakes(
    term: str, old_tag: TagName, new_tag: TagName, namesakes_remain: bool, renamed: str
) -> None:
    assert renamed_in_term(term, old_tag, new_tag, NAMESPACES, namesakes_remain) == renamed


@pytest.mark.parametrize(
    ("term", "tag", "namesakes_remain", "remaining"),
    [
        pytest.param("character:hero", HERO_A, True, "character:hero", id="still_names_the_others"),
        pytest.param("character:hero", HERO, True, "character:hero", id="still_names_the_owners_tags"),
        pytest.param("character:hero", HERO_A, False, None, id="none_left"),
        pytest.param("character:hero@studio_a", HERO_A, True, None, id="exactly_that_one"),
        pytest.param("character:hero@studio_b|villain", HERO_A, True, "character:hero@studio_b|villain", id="other"),
    ],
)
def test_a_deleted_tag_leaves_a_name_that_still_names_others(
    term: str, tag: TagName, namesakes_remain: bool, remaining: str | None
) -> None:
    assert without_tag_in_term(term, tag, NAMESPACES, namesakes_remain) == remaining


STUDIO_A = TagName("copyright", "studio_a")


@pytest.mark.parametrize(
    ("term", "replacements", "replaced"),
    [
        ("copyright:studio_a", [HERO, TagName("general", "kid")], "character:hero|general:kid"),
        ("copyright:studio_a", [HERO], "character:hero"),
        ("copyright:studio_a|rating:private", [], "rating:private"),  # owned nothing: as a deleted tag
        ("copyright:studio_b", [HERO], "copyright:studio_b"),  # not named: kept as written
    ],
)
def test_a_tag_can_be_replaced_by_several(term: str, replacements: list[TagName], replaced: str | None) -> None:
    assert replaced_in_term(term, STUDIO_A, replacements, NAMESPACES | {"copyright"}) == replaced
