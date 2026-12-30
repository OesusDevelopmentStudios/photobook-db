# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Media linked as variants. The red and the purple one are private: RESTRICTED does not see them."""

import threading
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import select

from photobook_db.db import Database
from photobook_db.db.models import Media, MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import AuthService, UserInfo
from photobook_db.services.search import TagMatch
from photobook_db.services.variants import VariantsService

from ...helpers import PASSWORD, raised_problem
from ..library_services import LibraryServices

EVERYTHING = Restrictions([])
RESTRICTED = Restrictions([TagMatch("rating", "private")])
PRIVATE_COLOURS = ("red", "purple")


class Library:
    """Photos named by their colour"""

    def __init__(self, database: Database, tmp_path: Path) -> None:
        self.services = LibraryServices(database, tmp_path)
        self.variants = VariantsService(database)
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
        return self.colours(self.variants.put_first(self.ids[colour], restrictions))

    def unlink(self, colour: str, restrictions: Restrictions = EVERYTHING) -> None:
        self.variants.unlink(self.ids[colour], restrictions)

    def variants_of(self, colour: str, restrictions: Restrictions = EVERYTHING) -> list[str]:
        return self.colours(self.variants.variants_of(self.ids[colour], restrictions))

    def delete(self, colour: str) -> int:
        """Returns the deletion's id."""
        self.services.deletions.delete_media([self.ids[colour]], self.user, EVERYTHING)
        with self.database.session() as session:
            deletion_id = session.get_one(MediaItem, self.ids[colour]).deletion_id
        assert deletion_id is not None
        return deletion_id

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


def test_an_item_without_links_has_no_variants(library: Library) -> None:
    assert library.variants_of("green") == []


def test_linked_items_are_variants_in_the_order_given(library: Library) -> None:
    assert library.link("blue", "red", "green") == ["blue", "red", "green"]

    for colour in ("blue", "red", "green"):
        assert library.variants_of(colour) == ["blue", "red", "green"]
    assert library.variants_of("yellow") == []


def test_an_item_given_twice_counts_once(library: Library) -> None:
    assert library.link("blue", "green", "blue") == ["blue", "green"]


@pytest.mark.parametrize(
    "groups, expected",
    [
        ([("green", "blue", "teal")], ["red", "blue", "teal"]),  # the removed one was the first
        ([("blue", "green")], ["blue", "red"]),  # it was not
        ([("navy", "red"), ("green", "blue")], ["navy", "red", "blue"]),  # both had variants
        ([("red", "navy")], ["red", "navy"]),
        ([("green", "red")], []),
        ([], []),
    ],
)
def test_one_item_takes_the_places_of_a_removed_one(
    library: Library, groups: list[tuple[str, ...]], expected: list[str]
) -> None:
    library.add(*{"red", "green", "blue", "teal", "navy"} - set(library.ids))
    for group in groups:
        library.link(*group)
    before = [library.variants.variants_of(library.ids[colour], EVERYTHING) for colour in ("red", "green")]
    library.delete("green")

    library.variants.take_places(library.ids["red"], [library.ids["green"]], before)

    assert library.variants_of("red") == expected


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
    assert library.variants_of("green") == []


def test_everyone_gets_only_the_variants_they_see(library: Library) -> None:
    library.link("red", "green", "blue")

    assert library.variants_of("green", RESTRICTED) == ["green", "blue"]


def test_nothing_tells_of_variants_the_user_cannot_see(library: Library) -> None:
    library.link("red", "green")

    assert library.variants_of("green", RESTRICTED) == []
    assert library.put_first("green", RESTRICTED) == []
    library.unlink("green", RESTRICTED)

    assert library.variants_of("green") == ["red", "green"]


def test_put_first_moves_a_variant_ahead_of_the_others(library: Library) -> None:
    library.link("red", "green", "blue")

    assert library.put_first("blue") == ["blue", "red", "green"]
    assert library.variants_of("red") == ["blue", "red", "green"]


def test_put_first_leaves_an_unseen_first_variant_in_its_place(library: Library) -> None:
    library.link("red", "green", "blue")

    assert library.put_first("blue", RESTRICTED) == ["blue", "green"]
    assert library.variants_of("green") == ["red", "blue", "green"]


def test_put_first_goes_ahead_of_unseen_variants_that_are_not_first(library: Library) -> None:
    library.link("green", "red", "blue")

    library.put_first("blue", RESTRICTED)

    assert library.variants_of("green") == ["blue", "green", "red"]


def test_linking_leaves_unseen_first_variants_ahead(library: Library) -> None:
    """The user knows neither the red nor the purple one, so does not take their place for those who see them."""
    library.add("purple")
    library.link("red", "green")
    library.link("purple", "blue")

    assert library.link("yellow", "green", "blue", restrictions=RESTRICTED) == ["yellow", "green", "blue"]
    assert library.variants_of("green") == ["red", "purple", "yellow", "green", "blue"]


def test_unlink_takes_out_one(library: Library) -> None:
    library.link("red", "green", "blue")

    library.unlink("red")

    assert library.variants_of("red") == []
    assert library.variants_of("green") == ["green", "blue"]


def test_the_last_one_left_is_an_item_without_variants(library: Library) -> None:
    library.link("green", "blue")

    library.unlink("green")

    assert library.variants_of("blue") == []
    assert library.link("yellow", "green") == ["yellow", "green"]
    assert library.variants_of("blue") == []
    assert library.link("blue", "yellow") == ["blue", "yellow", "green"]


def test_a_deleted_variant_is_none_until_it_is_back_in_its_place(library: Library) -> None:
    library.link("green", "red", "blue")

    deletion_id = library.delete("green")

    assert library.variants_of("red") == ["red", "blue"]
    assert raised_problem(lambda: library.variants_of("green")).status == 404

    library.services.deletions.undo_deletion(deletion_id)

    assert library.variants_of("red") == ["green", "red", "blue"]


def test_with_only_deleted_variants_left_nothing_changes(library: Library) -> None:
    library.link("green", "blue")
    deletion_id = library.delete("green")

    assert library.put_first("blue") == []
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
