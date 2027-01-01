# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Media linked as variants. The red and the purple one are private: RESTRICTED does not see them."""

import threading
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, Media, MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import AuthService, UserInfo
from photobook_db.services.media import VariantsService
from photobook_db.services.search import TagMatch

from ...helpers import PASSWORD, raised_problem
from ..library_services import LibraryServices

EVERYTHING = Restrictions([])
RESTRICTED = Restrictions([TagMatch("rating", "private")])
PRIVATE_COLOURS = ("red", "purple")


class Library:
    """Photos named by their colour"""

    def __init__(self, database: Database, tmp_path: Path) -> None:
        self.services = LibraryServices(database, tmp_path)
        self.variants = VariantsService(database, self.services.media)
        self.database = database
        self.user: UserInfo = AuthService(database).create_user("some_user", PASSWORD, may_delete_media=True)
        self.ids: dict[str, int] = {}

    def add(self, *colours: str) -> None:
        for colour in colours:
            tags = ("rating:private",) if colour in PRIVATE_COLOURS else ()
            self.ids[colour] = self.services.add_media(colour, tags).id

    def colours(self, item_ids: list[int]) -> list[str]:
        names = {item_id: colour for colour, item_id in self.ids.items()}
        return [names[item_id] for item_id in item_ids]

    def link(self, *colours: str, restrictions: Restrictions = EVERYTHING) -> list[str]:
        return self.colours(self.variants.link([self.ids[colour] for colour in colours], restrictions))

    def put_first(self, colour: str, restrictions: Restrictions = EVERYTHING) -> list[str]:
        """Ahead of those the user sees, which it gives in their order then"""
        others = [one for one in self.variants_of(colour, restrictions) if one != colour]
        self.set_order(colour, *others, restrictions=restrictions)
        return self.variants_of(colour, restrictions)

    def link_media(self, *colours: str, restrictions: Restrictions = EVERYTHING) -> list[str]:
        """The media these are in"""
        return self.colours(self.variants.link_media([self.media_of(colour) for colour in colours], restrictions))

    def unlink(self, colour: str, restrictions: Restrictions = EVERYTHING) -> None:
        self.variants.unlink(self.ids[colour], restrictions)

    def set_order(self, *colours: str, restrictions: Restrictions = EVERYTHING) -> None:
        """Of the media the first one is in"""
        self.variants.set_order(self.media_of(colours[0]), [self.ids[colour] for colour in colours], restrictions)

    def media_of(self, colour: str) -> int:
        with self.database.session() as session:
            return session.get_one(MediaItem, self.ids[colour]).media_id

    def variants_of(self, colour: str, restrictions: Restrictions = EVERYTHING) -> list[str]:
        return self.colours(self.variants.variants_of(self.media_of(colour), restrictions))

    def delete(self, colour: str) -> int:
        """Returns the deletion's id."""
        self.services.deletions.delete_media([self.ids[colour]], self.user, EVERYTHING)
        with self.database.session() as session:
            deletion_id = session.get_one(MediaItem, self.ids[colour]).deletion_id
        assert deletion_id is not None
        return deletion_id

    def merge(self, colour: str, *others: str) -> None:
        self.services.media.merge_duplicates(self.ids[colour], [self.ids[other] for other in others], {}, self.user)

    def delete_whole(self, *colours: str, restrictions: Restrictions = EVERYTHING) -> int:
        media_ids = [self.media_of(colour) for colour in colours]
        return self.services.deletions.delete_whole_media(media_ids, self.user, restrictions)

    def visible_ids(self) -> list[int]:
        """Not deleted, in the order they were added"""
        with self.database.session() as session:
            return list(session.scalars(select(MediaItem.id).where(NOT_DELETED).order_by(MediaItem.id)))

    def media_sizes(self) -> list[int]:
        """How many items each media has, deleted ones included"""
        with self.database.session() as session:
            items = Counter(session.scalars(select(MediaItem.media_id)))
            return sorted(items[media_id] for media_id in session.scalars(select(Media.id)))


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    library = Library(database, tmp_path)
    library.add("red", "green", "blue", "yellow")
    return library


def test_an_item_without_links_is_its_only_variant(library: Library) -> None:
    assert library.variants_of("green") == ["green"]


def test_linked_items_are_variants_in_the_order_given(library: Library) -> None:
    assert library.link("blue", "red", "green") == ["blue", "red", "green"]

    for colour in ("blue", "red", "green"):
        assert library.variants_of(colour) == ["blue", "red", "green"]
    assert library.variants_of("yellow") == ["yellow"]


def test_an_item_given_twice_counts_once(library: Library) -> None:
    assert library.link("blue", "green", "blue") == ["blue", "green"]


@pytest.mark.parametrize(
    "groups, expected",
    [
        ([("green", "blue", "teal")], ["white", "blue", "teal"]),  # the removed one was the first
        ([("blue", "green")], ["blue", "white"]),  # it was not
        ([("navy", "white"), ("green", "blue")], ["navy", "white", "blue"]),  # both had variants
        ([("white", "navy")], ["white", "navy"]),
        ([("green", "white")], ["white"]),
        ([], ["white"]),
    ],
)
def test_a_merged_item_takes_the_places_of_the_others(
    library: Library, groups: list[tuple[str, ...]], expected: list[str]
) -> None:
    library.add("white", "teal", "navy")
    for group in groups:
        library.link(*group)

    library.merge("white", "green")

    assert library.variants_of("white") == expected


def test_a_merge_that_fails_with_the_variants_changes_nothing(library: Library) -> None:
    library.add("white")
    library.link("green", "blue")
    with library.database.engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER refuse BEFORE UPDATE OF rank ON media_item BEGIN SELECT RAISE(ABORT, 'refused'); END"
        )

    with pytest.raises(IntegrityError, match="refused"):
        library.merge("white", "green")

    assert library.variants_of("green") == ["green", "blue"]
    assert library.services.deletions.list_deletions() == []


def test_linking_needs_two_different_items(library: Library) -> None:
    assert raised_problem(lambda: library.link("blue", "blue")).code == "validation_error"


def test_linking_joins_the_groups_with_all_their_members(library: Library) -> None:
    library.add("white", "black")
    library.link("green", "blue")
    library.link("yellow", "white")
    library.link("red", "black")

    assert library.link("green", "white") == ["green", "blue", "yellow", "white"]
    assert library.variants_of("red") == ["red", "black"]


def test_the_first_item_given_is_the_first_variant_also_of_a_group(library: Library) -> None:
    library.link("green", "blue")

    assert library.link("blue", "yellow") == ["blue", "green", "yellow"]


def test_linking_variants_again_only_changes_the_first(library: Library) -> None:
    library.link("green", "red", "blue")

    assert library.link("blue", "red") == ["blue", "green", "red"]


def test_linking_an_item_the_user_cannot_see_changes_nothing(library: Library) -> None:
    problem = raised_problem(lambda: library.link("green", "blue", "red", restrictions=RESTRICTED))

    assert problem.status == 404
    assert library.variants_of("green") == ["green"]


@pytest.mark.parametrize("unseen", ["red", "deleted", "missing"])
def test_a_media_the_user_sees_nothing_of_is_not_found(library: Library, unseen: str) -> None:
    library.delete("yellow")
    media_id = {"red": library.media_of("red"), "deleted": library.media_of("yellow"), "missing": 999}[unseen]

    assert raised_problem(lambda: library.variants.variants_of(media_id, RESTRICTED)).status == 404


def test_everyone_gets_only_the_variants_they_see(library: Library) -> None:
    library.link("red", "green", "blue")

    assert library.variants_of("green", RESTRICTED) == ["green", "blue"]


def test_nothing_tells_of_variants_the_user_cannot_see(library: Library) -> None:
    library.link("red", "green")

    assert library.variants_of("green", RESTRICTED) == ["green"]
    assert library.put_first("green", RESTRICTED) == ["green"]
    library.unlink("green", RESTRICTED)

    assert library.variants_of("green") == ["red", "green"]


def test_a_variant_moves_ahead_of_the_others(library: Library) -> None:
    library.link("red", "green", "blue")

    assert library.put_first("blue") == ["blue", "red", "green"]
    assert library.variants_of("red") == ["blue", "red", "green"]


def test_an_unseen_first_variant_stays_first(library: Library) -> None:
    library.link("red", "green", "blue")

    assert library.put_first("blue", RESTRICTED) == ["blue", "green"]
    assert library.variants_of("green") == ["red", "blue", "green"]


def test_a_new_first_variant_goes_ahead_of_unseen_ones_that_are_not_first(library: Library) -> None:
    library.link("green", "red", "blue")

    library.put_first("blue", RESTRICTED)

    assert library.variants_of("green") == ["blue", "red", "green"]


def test_variants_get_a_new_order(library: Library) -> None:
    library.link("red", "green", "blue", "yellow")

    library.set_order("yellow", "red", "blue", "green")

    assert library.variants_of("red") == ["yellow", "red", "blue", "green"]


def test_unseen_variants_keep_their_places_in_a_new_order(library: Library) -> None:
    library.add("purple")
    library.link("red", "green", "purple", "blue", "yellow")

    library.set_order("yellow", "green", "blue", restrictions=RESTRICTED)

    assert library.variants_of("red") == ["red", "yellow", "purple", "green", "blue"]


def test_a_deleted_first_variant_comes_back_behind_the_newly_chosen_one(library: Library) -> None:
    library.link("red", "green", "blue", "yellow")
    deletion_id = library.delete("green")
    another_id = library.delete("red")

    library.set_order("yellow", "blue")
    library.services.deletions.undo_deletion(deletion_id)
    library.services.deletions.undo_deletion(another_id)

    assert library.variants_of("red") == ["yellow", "red", "green", "blue"]


@pytest.mark.parametrize(
    "colours, restrictions",
    [
        (("green", "blue"), EVERYTHING),  # one is missing, e.g. linked meanwhile
        (("green", "blue", "red", "yellow"), EVERYTHING),  # one of another media
        (("red", "green", "blue", "blue"), EVERYTHING),
        (("green", "blue", "red"), RESTRICTED),  # they do not know the red one
    ],
)
def test_an_order_of_other_than_the_variants_is_refused(
    library: Library, colours: tuple[str, ...], restrictions: Restrictions
) -> None:
    library.link("red", "green", "blue")

    problem = raised_problem(lambda: library.set_order(*colours, restrictions=restrictions))

    assert (problem.status, problem.code) == (409, "variants_changed")
    assert library.variants_of("red") == ["red", "green", "blue"]


def test_a_media_the_user_sees_nothing_of_does_not_exist_for_them(library: Library) -> None:
    unseen = raised_problem(lambda: library.variants.set_order(library.media_of("red"), [], RESTRICTED))
    missing = raised_problem(lambda: library.variants.set_order(999, [], RESTRICTED))

    assert unseen.status == 404
    assert (unseen.code, unseen.title, unseen.detail) == (missing.code, missing.title, missing.detail)


def test_linking_leaves_unseen_first_variants_ahead(library: Library) -> None:
    """The user knows neither the red nor the purple one, so does not take their place for those who see them."""
    library.add("purple")
    library.link("red", "green")
    library.link("purple", "blue")

    assert library.link("yellow", "green", "blue", restrictions=RESTRICTED) == ["yellow", "green", "blue"]
    assert library.variants_of("green") == ["red", "purple", "yellow", "green", "blue"]


def test_linked_media_keep_the_order_of_their_variants(library: Library) -> None:
    library.link("green", "blue")
    library.link("yellow", "red")

    assert library.link_media("red", "blue") == ["yellow", "red", "green", "blue"]


def test_linking_media_leaves_unseen_first_variants_ahead(library: Library) -> None:
    library.link("red", "green", "blue")

    assert library.link_media("yellow", "blue", restrictions=RESTRICTED) == ["yellow", "green", "blue"]
    assert library.variants_of("green") == ["red", "yellow", "green", "blue"]


def test_a_media_the_user_sees_nothing_of_cannot_be_linked(library: Library) -> None:
    assert raised_problem(lambda: library.link_media("green", "red", restrictions=RESTRICTED)).status == 404
    assert library.variants_of("green") == ["green"]


def test_a_media_is_not_linked_to_itself(library: Library) -> None:
    library.link("green", "blue")

    problem = raised_problem(lambda: library.link_media("green", "blue"))

    assert (problem.status, problem.code) == (422, "validation_error")


def test_unlink_takes_out_one(library: Library) -> None:
    library.link("red", "green", "blue")

    library.unlink("red")

    assert library.variants_of("red") == ["red"]
    assert library.variants_of("green") == ["green", "blue"]


def test_the_last_one_left_is_an_item_without_variants(library: Library) -> None:
    library.link("green", "blue")

    library.unlink("green")

    assert library.variants_of("blue") == ["blue"]
    assert library.link("yellow", "green") == ["yellow", "green"]
    assert library.variants_of("blue") == ["blue"]
    assert library.link("blue", "yellow") == ["blue", "yellow", "green"]


def test_a_deleted_variant_is_none_until_it_is_back_in_its_place(library: Library) -> None:
    library.link("green", "red", "blue")

    deletion_id = library.delete("green")

    assert library.variants_of("red") == ["red", "blue"]

    library.services.deletions.undo_deletion(deletion_id)

    assert library.variants_of("red") == ["green", "red", "blue"]


def test_with_only_deleted_variants_left_nothing_changes(library: Library) -> None:
    library.link("green", "blue")
    deletion_id = library.delete("green")

    assert library.put_first("blue") == ["blue"]
    library.unlink("blue")
    library.services.deletions.undo_deletion(deletion_id)

    assert library.variants_of("blue") == ["green", "blue"]


def test_a_first_variant_chosen_after_a_deletion_stays_first(library: Library) -> None:
    library.link("yellow", "green", "blue")
    deletion_id = library.delete("yellow")

    library.put_first("blue")
    library.services.deletions.undo_deletion(deletion_id)

    assert library.variants_of("blue") == ["blue", "yellow", "green"]


def test_a_deleted_first_variant_the_user_never_saw_stays_first(library: Library) -> None:
    library.link("red", "green", "blue")
    deletion_id = library.delete("red")

    library.put_first("blue", RESTRICTED)
    library.services.deletions.undo_deletion(deletion_id)

    assert library.variants_of("blue") == ["red", "blue", "green"]


def test_the_others_stay_linked_when_one_is_deleted_for_good(library: Library) -> None:
    library.link("green", "red", "blue")

    library.services.media.remove_media_record(library.ids["green"])

    assert library.variants_of("red") == ["red", "blue"]


def test_a_whole_media_is_deleted_with_its_variants_as_one_deletion(library: Library) -> None:
    library.link("yellow", "red", "green")

    assert library.delete_whole("red", "blue") == 4

    [deletion] = library.services.deletions.list_deletions()
    assert library.colours([item.id for item in deletion.items]) in (
        ["yellow", "red", "green", "blue"], ["blue", "yellow", "red", "green"]  # variants side by side, in their order
    )
    library.services.deletions.undo_deletion(deletion.id)
    assert library.variants_of("red") == ["yellow", "red", "green"]


def test_unseen_variants_stay_when_a_media_is_deleted(library: Library) -> None:
    library.link("green", "red", "blue")
    library.link("yellow", "red")

    assert library.delete_whole("green", restrictions=RESTRICTED) == 3

    assert library.colours(library.visible_ids()) == ["red"]


@pytest.mark.parametrize("unseen", ["red", "deleted", "missing"])
def test_deleting_a_media_the_user_sees_nothing_of_deletes_nothing(library: Library, unseen: str) -> None:
    library.delete("yellow")
    media_ids = {"red": library.media_of("red"), "deleted": library.media_of("yellow"), "missing": 999}
    together = [library.media_of("green"), media_ids[unseen]]

    deletions = library.services.deletions
    problem = raised_problem(lambda: deletions.delete_whole_media(together, library.user, RESTRICTED))

    assert problem.status == 404
    assert library.colours(library.visible_ids()) == ["red", "green", "blue"]


def test_deleting_a_media_needs_the_permission(library: Library) -> None:
    library.user = replace(library.user, may_delete_media=False)

    assert raised_problem(lambda: library.delete_whole("green")).code == "delete_not_allowed"


def test_no_media_is_left_without_items(library: Library) -> None:
    assert library.media_sizes() == [1, 1, 1, 1]

    library.link("red", "green")
    library.link("blue", "yellow")
    assert library.media_sizes() == [2, 2]

    library.link("green", "blue")
    assert library.media_sizes() == [4]

    library.unlink("yellow")
    library.delete("red")
    assert library.media_sizes() == [1, 3]

    for colour in ("yellow", "red", "green"):
        library.services.media.remove_media_record(library.ids[colour])
    assert library.media_sizes() == [1]


def test_each_variant_keeps_its_own_tags(library: Library) -> None:
    library.link("green", "blue")

    library.services.media.change_tags(library.ids["green"], ["summer"], [], EVERYTHING)

    assert "general:summer" not in map(str, library.services.media.get_media(library.ids["blue"]).tags)


def has_summer(library: Library) -> list[str]:
    records = library.services.media.get_media_list(list(library.ids.values()))
    return library.colours([one.id for one in records if "general:summer" in map(str, one.tags)])


def test_a_tag_goes_to_all_variants_the_user_sees(library: Library) -> None:
    library.link("red", "green", "blue")
    change = library.services.media.change_tags_of_many
    named = [library.ids["yellow"], library.ids["blue"]]

    changed_ids = change(named, ["summer"], [], RESTRICTED, include_variants=True)

    assert library.colours(changed_ids) == ["yellow", "blue", "green"]  # not a word of the red one
    assert has_summer(library) == ["green", "blue", "yellow"]

    assert library.colours(change(named[1:], [], ["summer"], EVERYTHING, include_variants=True)) == [
        "blue", "red", "green",
    ]
    assert has_summer(library) == ["yellow"]


def test_an_unseen_item_has_no_variants_to_change(library: Library) -> None:
    library.link("red", "green")
    change = library.services.media.change_tags_of_many

    problem = raised_problem(
        lambda: change([library.ids["red"]], ["summer"], [], RESTRICTED, include_variants=True)
    )

    assert problem.status == 404
    assert has_summer(library) == []


def test_links_made_at_the_same_time_are_all_kept(library: Library) -> None:
    """Each joins one more item to the green one; without the lock, one would undo another."""
    others = ["blue", "yellow", "white", "black", "orange", "pink", "brown", "grey"]
    library.add(*others[2:])
    start = threading.Barrier(len(others))

    def link(colour: str) -> None:
        start.wait()
        library.link("green", colour)

    threads = [threading.Thread(target=link, args=(colour,)) for colour in others]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert set(library.variants_of("green")) == {"green", *others}
