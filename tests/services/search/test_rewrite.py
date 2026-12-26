# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.services.search import (
    TagMatch,
    owner_left_in_term,
    owner_renamed_in_term,
    parse_query,
    renamed_in_term,
    replaced_in_term,
    term_text,
    without_namespace_in_term,
    without_tag_in_term,
)
from photobook_db.services.tags import TagName

NAMESPACES = {"general", "rating", "character", "copyright"}
PRIVATE = TagName("rating", "private")
SECRET = TagName("rating", "secret")
HERO = TagName("character", "hero")
HERO_A = TagName("character", "hero", "studio_a")
HERO_B = TagName("character", "hero", "studio_b")
VILLAIN = TagName("character", "villain")
VILLAIN_A = TagName("character", "villain", "studio_a")


def parsed(term: str) -> TagMatch:
    [match] = parse_query(term, NAMESPACES).operands
    assert isinstance(match, TagMatch)
    return match


def texts(terms: list[TagMatch]) -> list[str]:
    return [term_text(term) for term in terms]


@pytest.mark.parametrize("term", ["rating:private", "character:*", "character:an*", "character:hero@sample_studio"])
def test_text_parses_back_to_the_same_term(term: str) -> None:
    assert term_text(parsed(term)) == term


@pytest.mark.parametrize(
    ("term", "old_tag", "new_tag", "namesakes_remain", "renamed"),
    [
        pytest.param("rating:private", PRIVATE, SECRET, False, ["rating:secret"], id="renamed"),
        pytest.param("rating:private", PRIVATE, HERO, False, ["character:hero"], id="to_another_namespace"),
        pytest.param("rating:public", PRIVATE, SECRET, False, ["rating:public"], id="another_tag"),
        pytest.param("rating:private*", PRIVATE, SECRET, False, ["rating:private*"], id="a_pattern"),
        pytest.param("character:hero", HERO, HERO_B, True, ["character:hero"], id="still_names_it_with_an_owner"),
        pytest.param("character:hero", HERO, VILLAIN, True, ["character:hero", "character:villain"], id="namesakes"),
        pytest.param("character:hero", HERO, VILLAIN, False, ["character:villain"], id="none_left"),
        pytest.param(
            "character:hero",
            HERO_A,
            VILLAIN_A,
            True,
            ["character:hero", "character:villain@studio_a"],
            id="an_owners_tag",
        ),
        pytest.param(
            "character:hero@studio_a", HERO_A, VILLAIN_A, True, ["character:villain@studio_a"], id="exactly_that_one"
        ),
        pytest.param(
            "character:hero@studio_b", HERO_A, VILLAIN_A, True, ["character:hero@studio_b"], id="another_owner"
        ),
    ],
)
def test_a_term_follows_a_renamed_tag(
    term: str, old_tag: TagName, new_tag: TagName, namesakes_remain: bool, renamed: list[str]
) -> None:
    assert texts(renamed_in_term(parsed(term), old_tag, new_tag, namesakes_remain)) == renamed


@pytest.mark.parametrize(
    ("term", "tag", "namesakes_remain", "remaining"),
    [
        pytest.param("rating:private", PRIVATE, False, [], id="goes"),
        pytest.param("rating:public", PRIVATE, False, ["rating:public"], id="another_tag"),
        pytest.param("rating:private*", PRIVATE, False, ["rating:private*"], id="a_pattern"),
        pytest.param("character:hero", HERO_A, True, ["character:hero"], id="still_names_the_others"),
        pytest.param("character:hero", HERO, True, ["character:hero"], id="still_names_the_owners_tags"),
        pytest.param("character:hero", HERO_A, False, [], id="none_left"),
        pytest.param("character:hero@studio_a", HERO_A, True, [], id="exactly_that_one"),
        pytest.param("character:hero@studio_b", HERO_A, True, ["character:hero@studio_b"], id="another_owner"),
    ],
)
def test_a_term_goes_with_a_deleted_tag(term: str, tag: TagName, namesakes_remain: bool, remaining: list[str]) -> None:
    assert texts(without_tag_in_term(parsed(term), tag, namesakes_remain)) == remaining


@pytest.mark.parametrize(
    ("term", "remaining"),
    [
        ("character:hero", []),
        ("character:*", []),  # patterns go with the namespace, unlike with a deleted tag
        ("rating:private", ["rating:private"]),
    ],
)
def test_a_removed_namespace_takes_its_tags_and_patterns(term: str, remaining: list[str]) -> None:
    assert texts(without_namespace_in_term(parsed(term), "character")) == remaining


@pytest.mark.parametrize(
    ("term", "replacements", "replaced"),
    [
        ("copyright:studio_a", [HERO, TagName("general", "kid")], ["character:hero", "general:kid"]),
        ("copyright:studio_a", [], []),  # owned nothing: as a deleted tag
        ("copyright:studio_b", [HERO], ["copyright:studio_b"]),
    ],
)
def test_a_tag_can_be_replaced_by_several(term: str, replacements: list[TagName], replaced: list[str]) -> None:
    assert texts(replaced_in_term(parsed(term), TagName("copyright", "studio_a"), replacements)) == replaced


# The game no longer belongs to the studio: what named the studio, or a tag of its, also names the game's.
@pytest.mark.parametrize(
    ("term", "rewritten"),
    [
        ("copyright:sample_studio", ["copyright:sample_studio", "copyright:sample_game"]),
        ("character:hero@sample_studio", ["character:hero@sample_studio", "character:hero@sample_game"]),
        ("copyright:sample_game@sample_studio", ["copyright:sample_game"]),  # the game itself, now without owner
        ("copyright:sample_studio*", ["copyright:sample_studio*"]),  # a pattern, not a tag
        ("character:hero@another_studio", ["character:hero@another_studio"]),
    ],
)
def test_terms_follow_a_game_leaving_its_studio(term: str, rewritten: list[str]) -> None:
    game = TagName("copyright", "sample_game", "sample_studio")

    assert texts(owner_left_in_term(parsed(term), game, "sample_studio")) == rewritten


@pytest.mark.parametrize(
    ("term", "rewritten"),
    [
        ("character:hero@sample_studio", ["character:hero@new_studio"]),
        ("character:hero@another_studio", ["character:hero@another_studio"]),
        ("character:hero", ["character:hero"]),
    ],
)
def test_tags_of_a_renamed_owner_keep_being_named(term: str, rewritten: list[str]) -> None:
    assert texts(owner_renamed_in_term(parsed(term), "sample_studio", "new_studio")) == rewritten
