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
