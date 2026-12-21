# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A copyright tag set by hand stays until someone takes it off; one that only an owned tag brings goes with the last of
them. Both can be true of the same tag."""

from pathlib import Path

import pytest

from photobook_db.db import Database

from .origins_library import Library

HERO = "character:hero@studio_a"
KID = "general:kid@studio_a"
STUDIO_A = "copyright:studio_a"


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


def test_a_photo_can_have_a_copyright_without_owned_tags(library: Library) -> None:
    item = library.add_media("red").id

    library.change(item, add=("copyright:Studio A",))
    assert library.origins(item) == {STUDIO_A: "user"}

    library.change(item, add=("general:summer",))
    assert library.origins(item) == {STUDIO_A: "user", "general:summer": "user"}

    library.change(item, remove=(STUDIO_A,))
    assert library.origins(item) == {"general:summer": "user"}
    assert library.blocks(item) == set()


def test_one_from_an_owner_goes_with_the_owners_last_tag(library: Library) -> None:
    item = library.add_media("red", (HERO, KID)).id
    assert library.origins(item)[STUDIO_A] == "owner"

    library.change(item, remove=(HERO,))
    assert library.origins(item) == {KID: "user", STUDIO_A: "owner"}

    library.change(item, remove=(KID,))
    assert library.origins(item) == {}


@pytest.mark.parametrize("by_hand_first", [True, False])
def test_one_also_set_by_hand_outlives_the_owners_tags(library: Library, by_hand_first: bool) -> None:
    first, second = (STUDIO_A, HERO) if by_hand_first else (HERO, STUDIO_A)
    item = library.add_media("red", (first,)).id
    library.change(item, add=(second,))
    assert library.origins(item) == {HERO: "user", STUDIO_A: "user"}

    library.change(item, remove=(HERO,))

    assert library.origins(item) == {STUDIO_A: "user"}


def test_taking_one_off_leaves_it_while_the_owner_has_a_tag(library: Library) -> None:
    item = library.add_media("red", (HERO, STUDIO_A)).id

    library.change(item, remove=(STUDIO_A,))
    assert library.origins(item) == {HERO: "user", STUDIO_A: "owner"}

    library.change(item, remove=(HERO,))
    assert library.origins(item) == {}


def test_one_set_by_hand_is_not_the_taggers(library: Library) -> None:
    item = library.add_media("red", (HERO,)).id
    library.give(item, "auto", HERO)
    assert library.auto_tags(item) == [HERO, STUDIO_A]

    library.change(item, add=(STUDIO_A,))
    assert library.auto_tags(item) == [HERO]

    library.media.remove_automatic_tags()
    assert library.origins(item) == {STUDIO_A: "user"}


def test_a_renamed_owner_takes_both_kinds_along(library: Library) -> None:
    by_hand = library.add_media("red", (STUDIO_A,)).id
    by_tag = library.add_media("blue", (HERO,)).id

    library.rename(STUDIO_A, "copyright:studio_b")

    assert library.origins(by_hand) == {"copyright:studio_b": "user"}
    assert library.origins(by_tag) == {"character:hero@studio_b": "user", "copyright:studio_b": "owner"}


def test_merged_owners_set_nothing_by_hand(library: Library) -> None:
    """The items the other owner had are changed in the same go."""
    by_hand = library.add_media("red", (STUDIO_A, "character:villain@studio_b")).id
    others = library.add_media("blue", ("character:villain@studio_b",)).id
    others_by_hand = library.add_media("green", ("copyright:studio_b",)).id

    library.rename(STUDIO_A, "copyright:studio_b")

    assert library.origins(by_hand)["copyright:studio_b"] == "user"
    assert library.origins(others)["copyright:studio_b"] == "owner"
    assert library.origins(others_by_hand) == {"copyright:studio_b": "user"}


def test_a_deleted_owner_goes_from_every_item(library: Library) -> None:
    by_hand = library.add_media("red", (STUDIO_A, "general:summer")).id
    by_tag = library.add_media("blue", (HERO,)).id

    library.tag_admin.delete_tag(library.tags.parse_tag(STUDIO_A), None)

    assert library.origins(by_hand) == {"general:summer": "user"}
    assert library.origins(by_tag) == {"character:hero": "user"}


def test_folders_do_not_follow_it(library: Library) -> None:
    """It changes with other tags, so files would move for them."""
    assert "copyright" not in library.tags.folder_namespace_names()
