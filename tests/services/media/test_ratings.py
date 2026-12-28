# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Every media item has one rating, the most open where nobody gave one; the ratings have an order."""

from pathlib import Path

import pytest

from photobook_db.db import Database
from photobook_db.services.auth import UserLimits
from photobook_db.services.tags import TagName

from ...helpers import raised_problem
from .origins_library import Library

PUBLIC, PRIVATE = TagName("rating", "public"), TagName("rating", "private")
RESTRICTED = TagName("rating", "restricted")


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    """With a third rating, the strictest"""
    library = Library(database, tmp_path)
    library.tag_admin.create_tag("rating:restricted")
    return library


def rating_of(library: Library, media_id: int) -> str:
    [rating] = [tag.name for tag in library.media.get_media(media_id).tags if tag.namespace == "rating"]
    return rating


def test_a_new_rating_is_the_strictest(library: Library) -> None:
    assert library.tags.ratings() == [PUBLIC, PRIVATE, RESTRICTED]


@pytest.mark.parametrize(
    ("given", "rating"), [((), "public"), (("rating:private",), "private"), (("general:house",), "restricted")]
)
def test_an_item_is_as_open_as_can_be_unless_its_tags_say_else(
    library: Library, given: tuple[str, ...], rating: str
) -> None:
    library.imply("general:house", "rating:restricted")

    assert rating_of(library, library.add_media("red", given).id) == rating


def test_a_rating_can_be_replaced_but_not_taken_off(library: Library) -> None:
    item = library.add_media("red", ("rating:private", "general:summer")).id

    library.change(item, remove=("rating:private", "general:summer"))

    assert library.origins(item) == {"rating:private": "user"}

    library.change(item, add=("rating:restricted",), remove=("rating:private",))

    assert library.origins(item) == {"rating:restricted": "user"}


def test_a_renamed_rating_keeps_its_place(library: Library) -> None:
    item = library.add_media("red", ("rating:private",)).id

    library.rename("rating:private", "rating:family")

    assert library.tags.ratings() == [PUBLIC, TagName("rating", "family"), RESTRICTED]
    assert rating_of(library, item) == "family"


def user_up_to(library: Library, rating: str) -> int:
    return library.auth.create_user(f"up_to_{rating}", "a long password", limits=UserLimits((), rating)).id


def test_a_deleted_ratings_items_get_the_next_stricter_one_and_nobody_sees_more(library: Library) -> None:
    item = library.add_media("red", ("rating:private",)).id
    users = {rating: user_up_to(library, rating) for rating in ("public", "private", "restricted")}

    library.tag_admin.delete_tag(PRIVATE, None)

    assert library.tags.ratings() == [PUBLIC, RESTRICTED]
    assert rating_of(library, item) == "restricted"
    assert {rating: library.access.limits(user).max_rating for rating, user in users.items()} == {
        "public": "public", "private": "public", "restricted": "restricted"
    }


def test_the_strictest_ratings_items_go_to_the_next_more_open_one(library: Library) -> None:
    item = library.add_media("red", ("rating:restricted",)).id
    users = {rating: user_up_to(library, rating) for rating in ("public", "restricted")}

    library.tag_admin.delete_tag(RESTRICTED, None)

    assert rating_of(library, item) == "private"
    assert {rating: library.access.limits(user).max_rating for rating, user in users.items()} == {
        "public": "public", "restricted": "private"
    }


def test_the_most_open_rating_stays_while_it_is_a_users_highest(library: Library) -> None:
    item = library.add_media("red").id
    user = user_up_to(library, "public")

    problem = raised_problem(lambda: library.tag_admin.delete_tag(PUBLIC, None))

    assert (problem.status, problem.code) == (409, "rating_in_use")
    assert problem.detail is not None and problem.detail.startswith("up_to_public may see nothing stricter.")
    assert rating_of(library, item) == "public" and library.access.limits(user).max_rating == "public"


def test_a_renamed_rating_stays_a_users_highest(library: Library) -> None:
    user = user_up_to(library, "private")

    library.rename("rating:private", "rating:family")

    assert library.access.limits(user).max_rating == "family"


def test_the_last_rating_stays(library: Library) -> None:
    item = library.add_media("red").id
    library.tag_admin.delete_tag(PRIVATE, None)
    library.tag_admin.delete_tag(PUBLIC, None)
    assert rating_of(library, item) == "restricted"

    problem = raised_problem(lambda: library.tag_admin.delete_tag(RESTRICTED, None))

    assert (problem.status, problem.code) == (409, "last_rating")
    assert rating_of(library, item) == "restricted"
