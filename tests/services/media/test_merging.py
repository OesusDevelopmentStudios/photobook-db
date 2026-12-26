# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Duplicates merged into one of them: it gets their tags and album places, they go to Recovery."""

from pathlib import Path

import pytest
from sqlalchemy import text

from photobook_db.db import Database
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import UserInfo
from photobook_db.services.tags import TagName

from ...helpers import PASSWORD, raised_problem
from ..library_services import LibraryServices
from .origins_library import Library


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


@pytest.fixture
def admin(library: Library) -> UserInfo:
    return library.auth.create_user("some_user", PASSWORD, may_delete_media=True)


def merge(library: Library, admin: UserInfo, kept: int, *others: int, **chosen: str) -> None:
    values = {namespace: TagName(namespace, value) for namespace, value in chosen.items()}
    library.media.merge_duplicates(kept, list(others), values, admin)


def differing(library: Library, kept: int, *others: int) -> dict[str, list[str]]:
    values = library.media.differing_values(kept, list(others))
    return {namespace: [value.name for value in tags] for namespace, tags in values.items()}


def tag_texts(library: Library, media_id: int) -> list[str]:
    return [str(tag) for tag in library.media.get_media(media_id).tags]


def album(library: Library, name: str) -> list[int]:
    """Its media in order, deleted ones left out"""
    with library.database.engine.connect() as connection:
        return list(connection.scalars(
            text("SELECT media.id FROM media JOIN media_tag ON media_tag.media_id = media.id JOIN tag ON "
                 "tag.id = media_tag.tag_id WHERE tag.name = :name AND media.deletion_id IS NULL "
                 "ORDER BY media_tag.position, media.id"),
            {"name": name},
        ))


def test_the_kept_one_gets_the_others_tags(library: Library, admin: UserInfo) -> None:
    kept = library.add_media("red", ("beach",)).id
    others = [library.add_media("green", ("sea", "beach")).id, library.add_media("blue", ("season:summer",)).id]

    merge(library, admin, kept, *others)

    assert library.origins(kept) == dict.fromkeys(["general:beach", "general:sea", "season:summer"], "user")
    [deletion] = library.deletions.list_deletions()
    assert [item.id for item in deletion.items] == others
    assert "general:beach" not in tag_texts(library, others[1])  # they stay as they were


def test_each_files_own_description_stays_with_it(library: Library, admin: UserInfo) -> None:
    kept, other = library.add_media("red").id, library.add_media("green").id
    library.media.set_meta_tags(other, [TagName("meta", "animated")])

    merge(library, admin, kept, other)

    assert "meta:animated" in tag_texts(library, other) and "meta:animated" not in tag_texts(library, kept)


def test_the_kept_one_takes_the_others_places_in_albums(library: Library, admin: UserInfo) -> None:
    first, late, early, kept, last = (
        library.add_media(colour, tags).id
        for colour, tags in {
            "red": ("album:trip",), "green": ("album:trip",), "blue": ("album:trip", "album:home"),
            "teal": ("album:home",), "navy": ("album:trip",),
        }.items()
    )
    library.media.move_in_album("trip", [early], late, Restrictions([]))
    assert album(library, "trip") == [first, early, late, last]

    merge(library, admin, kept, late, early)

    assert album(library, "trip") == [first, kept, last]
    assert album(library, "home") == [kept]
    library.deletions.undo_deletion(library.deletions.list_deletions()[0].id)
    assert set(album(library, "trip")[1:3]) == {early, kept} and album(library, "home") == [early, kept]


def test_the_kept_one_keeps_its_own_place_in_an_album(library: Library, admin: UserInfo) -> None:
    other, between, kept = (library.add_media(colour, ("album:trip",)).id for colour in ("red", "green", "blue"))

    merge(library, admin, kept, other)

    assert album(library, "trip") == [between, kept]


def test_asks_where_values_differ(library: Library, admin: UserInfo) -> None:
    """The kept one's comes first, but of ratings the strictest"""
    kept = library.add_media("red", ("season:winter", "beach")).id
    others = [
        library.add_media("green", ("season:summer", "rating:private", "sea")).id,
        library.add_media("blue", ("season:winter",)).id,
    ]
    assert differing(library, kept, *others) == {"season": ["winter", "summer"], "rating": ["private", "public"]}

    for chosen in ({}, {"season": "summer"}, {"season": "spring", "rating": "public"}):
        problem = raised_problem(lambda: merge(library, admin, kept, *others, **chosen))
        assert (problem.status, problem.code) == (409, "value_not_chosen")
    assert library.deletions.list_deletions() == [] and "general:sea" not in tag_texts(library, kept)

    merge(library, admin, kept, *others, season="summer", rating="private")

    assert library.origins(kept) == dict.fromkeys(
        ["general:beach", "general:sea", "season:summer", "rating:private"], "user"
    )


def test_asks_nothing_where_they_agree_or_only_one_has_a_value(library: Library) -> None:
    kept, first, second = (
        library.add_media(colour, tags).id
        for colour, tags in {"red": (), "green": ("season:summer",), "blue": ("season:summer", "sea")}.items()
    )

    assert differing(library, kept, first, second) == {}


def test_the_taggers_tags_stay_the_taggers(library: Library, admin: UserInfo) -> None:
    """But a tag a person gave one of them is theirs, and one a person took off the kept one stays off."""
    kept = library.add_media("red", ("beach",)).id
    first = library.add_media("green", ("beach", "sea", "sand", "sky")).id
    second = library.add_media("blue", ("sand", "beach")).id
    library.give(second, "auto", "general:beach")
    library.give(kept, "auto", "general:beach")
    library.give(first, "auto", "general:sea", "general:sand", "general:sky")
    library.block(kept, "general:sky")

    merge(library, admin, kept, first, second)

    assert library.origins(kept) == {"general:beach": "user", "general:sea": "auto", "general:sand": "user"}


@pytest.mark.parametrize(
    "category, expected",
    [
        ("artwork", {"general:beach": "auto", "general:wave": "user"}),
        ("photo", {"general:sea": "auto", "general:wave": "user"}),
    ],
)
def test_the_taggers_tags_stay_in_their_category(
    library: Library, admin: UserInfo, category: str, expected: dict[str, str]
) -> None:
    kept = library.add_media("red", ("beach", "wave")).id
    other = library.add_media("green", ("sea", "wave", "category:photo")).id
    library.give(kept, "auto", "general:beach", "general:wave")
    library.give(other, "auto", "general:sea")

    merge(library, admin, kept, other, category=category)

    assert library.origins(kept) == expected
    assert f"category:{category}" in tag_texts(library, kept)


def test_the_taggers_tags_come_with_the_category(library: Library, admin: UserInfo) -> None:
    kept = LibraryServices.add_media(library, "red").id  # without a category
    other = library.add_media("green", ("sea",)).id
    library.give(other, "auto", "general:sea")

    merge(library, admin, kept, other)

    assert library.origins(kept) == {"general:sea": "auto"}


def test_a_chosen_value_of_the_taggers_is_confirmed(library: Library, admin: UserInfo) -> None:
    kept, other = library.add_media("red", ("season:winter",)).id, library.add_media("green", ("season:summer",)).id
    library.give(kept, "auto", "season:winter")

    merge(library, admin, kept, other, season="winter")

    assert library.origins(kept) == {"season:winter": "kept"}


def test_copyright_tags_follow_their_owners(library: Library, admin: UserInfo) -> None:
    kept, other = library.add_media("red").id, library.add_media("green", ("character:hero@sample_studio",)).id

    merge(library, admin, kept, other)

    assert library.origins(kept) == {"character:hero@sample_studio": "user", "copyright:sample_studio": "owner"}


def test_a_value_another_tag_rules_out_cannot_be_chosen(library: Library, admin: UserInfo) -> None:
    kept = library.add_media("red", ("season:winter",)).id
    other = library.add_media("green", ("swimming", "season:summer")).id
    library.imply("general:swimming", "season:summer")

    problem = raised_problem(lambda: merge(library, admin, kept, other, season="winter"))

    assert (problem.status, problem.code) == (409, "value_implied")
    assert library.origins(kept) == {"season:winter": "user"} and library.deletions.list_deletions() == []


def test_the_kept_file_moves_where_its_tags_put_it(library: Library, admin: UserInfo) -> None:
    kept = library.add_media("red").id
    other = library.add_media("green", ("author:sample_author",)).id

    merge(library, admin, kept, other)

    record = library.media.get_media(kept)
    assert "sample_author" in record.storage_path
    assert library.storage.absolute_path(record.storage_path).exists()


def test_changes_nothing_if_one_is_gone(library: Library, admin: UserInfo) -> None:
    kept, gone = library.add_media("red").id, library.add_media("blue").id
    other = library.add_media("green", ("sea",)).id
    library.deletions.delete_media([gone], admin, Restrictions([]))

    assert raised_problem(lambda: merge(library, admin, kept, other, gone)).status == 404
    assert raised_problem(lambda: merge(library, admin, gone, other)).status == 404

    assert len(library.deletions.list_deletions()) == 1 and library.origins(kept) == {}
