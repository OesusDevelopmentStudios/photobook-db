# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A copyright tag may have an owner: sample_game@sample_studio. An item with a tag of the game gets the copyright tags
of both, so that copyright:sample_studio finds it and a restriction on it hides it."""

from pathlib import Path

import pytest

from photobook_db.db import Database
from photobook_db.utils.problems import Problem

from .origins_library import Library

HERO = "character:hero@sample_game"
GAME = "copyright:sample_game@sample_studio"
STUDIO = "copyright:sample_studio"


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    """The game belongs to the studio: typed so on a first item, as anyone may for a new copyright tag."""
    library = Library(database, tmp_path)
    library.add_media("grey", (GAME,))
    return library


def test_a_tag_of_the_game_brings_the_studio_too(library: Library) -> None:
    item = library.add_media("red", (HERO,)).id
    assert library.origins(item) == {HERO: "user", GAME: "owner", STUDIO: "owner"}

    library.change(item, remove=(HERO,))

    assert library.origins(item) == {}


# Written without its owner, it is the game there is.
def test_the_game_set_by_hand_brings_the_studio(library: Library) -> None:
    item = library.add_media("red", ("copyright:sample_game",)).id
    assert library.origins(item) == {GAME: "user", STUDIO: "owner"}

    library.change(item, remove=("copyright:sample_game",))

    assert library.origins(item) == {}


def test_the_studio_set_by_hand_outlives_the_games_tags(library: Library) -> None:
    item = library.add_media("red", (HERO, STUDIO)).id

    library.change(item, remove=(HERO,))

    assert library.origins(item) == {STUDIO: "user"}


def test_a_tag_the_studio_owns_itself_brings_only_the_studio(library: Library) -> None:
    item = library.add_media("red", ("character:hero@sample_studio",)).id

    assert library.origins(item) == {"character:hero@sample_studio": "user", STUDIO: "owner"}


# A copyright name is one tag; its owner is set on its own, never by a rename.
def test_a_renamed_game_keeps_its_owner(library: Library) -> None:
    item = library.add_media("red", (HERO,)).id

    library.rename(GAME, "copyright:other_game")

    assert library.origins(item) == {
        "character:hero@other_game": "user",
        "copyright:other_game@sample_studio": "owner",
        STUDIO: "owner",
    }
    assert library.tags.owner_names() == ["other_game", "sample_studio"]  # one tag of each name
    assert library.tags.copyright_owners() == {"other_game": "sample_studio"}


def test_a_game_merged_into_another_gets_its_owner(library: Library) -> None:
    item = library.add_media("red", ("copyright:old_game",)).id

    library.rename("copyright:old_game", "copyright:sample_game")

    assert library.origins(item) == {GAME: "user", STUDIO: "owner"}
    assert library.tags.owner_names() == ["sample_game", "sample_studio"]


def test_a_rename_gives_no_owner(library: Library) -> None:
    library.add_media("red", ("copyright:old_game",))

    with pytest.raises(Problem) as raised:
        library.rename("copyright:old_game", "copyright:new_game@sample_studio")

    assert raised.value.detail == "A copyright tag keeps its owner when it is renamed."


# The game is new and named in the same go: its hero brings it as it is given, not a namesake without owner.
def test_a_new_game_given_with_its_hero(database: Database, tmp_path: Path) -> None:
    library = Library(database, tmp_path)

    item = library.add_media("red", ("copyright:new_game@sample_studio", "character:hero@new_game")).id

    assert library.origins(item) == {
        "character:hero@new_game": "user",
        "copyright:new_game@sample_studio": "user",
        STUDIO: "owner",
    }
    assert library.tags.owner_names() == ["new_game", "sample_studio"]


def owner(library: Library, tag: str, new_owner: str | None) -> None:
    """As the admin sets it on the tag's page"""
    library.tag_admin.set_owner(library.tags.parse_tag(tag), new_owner, None)


def test_an_admin_gives_a_copyright_tag_an_owner(library: Library) -> None:
    item = library.add_media("red", ("character:hero@other_game",)).id

    owner(library, "copyright:other_game", "sample_studio")

    assert library.origins(item) == {
        "character:hero@other_game": "user",
        "copyright:other_game@sample_studio": "owner",
        STUDIO: "owner",
    }
    assert library.tags.copyright_owners() == {"sample_game": "sample_studio", "other_game": "sample_studio"}


def test_an_admin_changes_and_removes_a_games_owner(library: Library) -> None:
    item = library.add_media("red", (HERO,)).id

    owner(library, GAME, "another_studio")
    assert library.origins(item) == {
        HERO: "user",
        "copyright:sample_game@another_studio": "owner",
        "copyright:another_studio": "owner",
    }

    owner(library, "copyright:sample_game@another_studio", None)
    assert library.origins(item) == {HERO: "user", "copyright:sample_game": "owner"}
    assert library.tags.owner_names() == ["another_studio", "sample_game", "sample_studio"]  # one tag of each name


@pytest.mark.parametrize(
    ("tag", "new_owner", "detail"),
    [
        (GAME, "sample_game", "A copyright tag cannot own itself."),
        ("copyright:other_game", "sample_game",
         "copyright:sample_game belongs to sample_studio: a copyright tag that has an owner owns no other one."),
        (STUDIO, "holding",
         "copyright:sample_studio owns copyright:sample_game: a copyright tag that owns another has no owner."),
    ],
)
def test_owners_set_by_the_admin_go_two_levels_deep(
    library: Library, tag: str, new_owner: str, detail: str
) -> None:
    library.add_media("red", ("copyright:other_game",))

    with pytest.raises(Problem) as raised:
        owner(library, tag, new_owner)

    assert (raised.value.code, raised.value.detail) == ("invalid_tag", detail)


# The studio's games follow it; it stays one tag of each name.
def test_a_renamed_studio_keeps_its_games(library: Library) -> None:
    item = library.add_media("red", (HERO,)).id

    library.rename(STUDIO, "copyright:new_studio")

    assert library.origins(item) == {
        HERO: "user",
        "copyright:sample_game@new_studio": "owner",
        "copyright:new_studio": "owner",
    }
    assert library.tags.owner_names() == ["new_studio", "sample_game"]


def test_a_studio_merged_into_another_takes_its_games_along(library: Library) -> None:
    item = library.add_media("red", (HERO,)).id
    library.add_media("green", ("copyright:other_studio",))

    library.rename(STUDIO, "copyright:other_studio")

    assert library.origins(item) == {
        HERO: "user",
        "copyright:sample_game@other_studio": "owner",
        "copyright:other_studio": "owner",
    }
    assert library.tags.owner_names() == ["other_studio", "sample_game"]


def test_a_studio_with_games_merged_into_a_game_is_refused(library: Library) -> None:
    library.add_media("green", ("copyright:other_game@other_studio",))

    with pytest.raises(Problem) as raised:
        library.rename(STUDIO, "copyright:other_game")

    assert raised.value.detail == (
        "copyright:other_game belongs to other_studio: a copyright tag that has an owner owns no other one."
    )


def test_a_deleted_studio_leaves_its_games_without_owner(library: Library) -> None:
    item = library.add_media("red", (HERO,)).id

    library.tag_admin.delete_tag(library.tags.parse_tag(STUDIO), None)

    assert library.origins(item) == {HERO: "user", "copyright:sample_game": "owner"}
    assert library.tags.owner_names() == ["sample_game"]


# Nobody sees more: a restriction that hid the game's items through the studio still hides them.
@pytest.mark.parametrize(
    ("change", "restricted", "after"),
    [
        ("owner removed", STUDIO, ["copyright:sample_game", STUDIO]),
        ("owner removed", "character:hero@sample_studio", [HERO, "character:hero@sample_studio"]),
        ("owner removed", "general:summer", ["general:summer"]),
        ("studio deleted", STUDIO, ["copyright:sample_game"]),  # its owned tags instead, as for any deleted owner
        ("studio deleted", "character:hero@sample_studio", [HERO, "character:hero@sample_studio"]),
    ],
)
def test_restrictions_follow_a_game_leaving_its_studio(
    library: Library, change: str, restricted: str, after: list[str]
) -> None:
    user = library.auth.create_user("restricted_user", "a-long-password")
    library.auth.update_user(user.id, limits=library.access.checked_limits([restricted], None))

    if change == "owner removed":
        owner(library, GAME, None)
    else:
        library.tag_admin.delete_tag(library.tags.parse_tag(STUDIO), None)

    assert list(library.access.limits(user.id).restricted_tags) == after


def test_restrictions_follow_a_renamed_studio(library: Library) -> None:
    user = library.auth.create_user("restricted_user", "a-long-password")
    library.auth.update_user(user.id, limits=library.access.checked_limits(["character:hero@sample_studio"], None))

    library.rename(STUDIO, "copyright:new_studio")

    assert list(library.access.limits(user.id).restricted_tags) == ["character:hero@new_studio"]
