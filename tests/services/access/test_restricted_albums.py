# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A user restricted from an album is so from the album itself, whatever it is called later."""

from pathlib import Path

import pytest
from sqlalchemy import select

from photobook_db.db import Database
from photobook_db.db.models import Album, album_restriction
from photobook_db.services.access import AccessService, Restrictions
from photobook_db.services.albums import AlbumsService
from photobook_db.services.auth import AuthService, Role, UserLimits
from photobook_db.services.media import VariantsService
from photobook_db.services.tags import TagName

from ...helpers import PASSWORD, raised_problem
from ..library_services import LibraryServices

TRIP = TagName("album", "trip")
JOURNEY = TagName("album", "journey")
EVERYTHING = Restrictions([])


class Library(LibraryServices):
    """The red photo is in the album trip, the green one in trip_2, the blue one in none."""

    def __init__(self, database: Database, tmp_path: Path) -> None:
        super().__init__(database, tmp_path)
        self.access = AccessService(database, self.tags.namespace_names)
        self.auth = AuthService(database)
        self.user = self.auth.create_user("restricted_user", PASSWORD)
        self.ids = {
            colour: self.add_media(colour, tags).id
            for colour, tags in {"red": ("album:trip",), "green": ("album:trip_2",), "blue": ()}.items()
        }

    def restrict(self, *tags: str) -> None:
        self.auth.update_user(self.user.id, limits=self.access.checked_limits(list(tags), None))

    def restricted(self) -> list[str]:
        return list(self.access.limits(self.user.id).restricted_tags)

    def restrictions(self) -> Restrictions:
        return self.access.restrictions_for(self.user)

    def seen(self) -> list[str]:
        restrictions = self.restrictions()
        return [colour for colour, item_id in self.ids.items() if self.media.is_visible(item_id, restrictions)]


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


def test_an_emptied_album_stays_hidden_when_it_is_filled_again(library: Library) -> None:
    library.restrict("album:trip")
    library.media.change_tags(library.ids["red"], [], ["album:trip"], EVERYTHING)
    library.media.change_tags(library.ids["green"], ["album:trip"], [], EVERYTHING)

    assert library.restricted() == ["album:trip"]
    assert library.seen() == ["red", "blue"]


def test_hides_the_album_and_its_media(library: Library) -> None:
    library.restrict("Album:Trip", "general:draft")

    assert library.restricted() == ["album:trip", "general:draft"]
    assert library.seen() == ["green", "blue"]
    restrictions = library.restrictions()
    assert restrictions.active
    assert restrictions.is_tag_hidden(TRIP) and not restrictions.is_tag_hidden(TagName("album", "trip_2"))
    assert not restrictions.is_tag_hidden(TagName("general", "trip"))
    problem = raised_problem(lambda: library.media.change_tags(library.ids["blue"], ["album:trip"], [], restrictions))
    assert (problem.status, problem.code) == (422, "invalid_tag")


def test_only_an_album_is_enough_to_be_restricted(library: Library) -> None:
    library.restrict("album:trip")

    assert library.restrictions().active


def test_holds_beside_a_highest_rating(library: Library) -> None:
    library.ids["yellow"] = library.add_media("yellow", ("rating:private",)).id
    library.auth.update_user(library.user.id, limits=library.access.checked_limits(["album:trip"], "public"))

    assert library.seen() == ["green", "blue"]


def test_hides_every_variant_of_a_media_in_the_album(library: Library) -> None:
    library.restrict("album:trip")

    VariantsService(library.database, library.media).link([library.ids["blue"], library.ids["red"]], EVERYTHING)

    assert library.seen() == ["green"]


def test_holds_through_a_rename(library: Library) -> None:
    library.restrict("album:trip")

    library.media.replace_tag(TRIP, JOURNEY)
    another = library.add_media("yellow", ("album:trip",)).id  # another album of the old name

    assert library.restricted() == ["album:journey"]
    assert library.seen() == ["green", "blue"]
    assert library.media.is_visible(another, library.restrictions())


@pytest.mark.parametrize("restricted", [["album:trip"], ["album:trip", "album:trip_2"], ["album:trip_2"]])
def test_a_merged_album_is_restricted_if_either_was(library: Library, restricted: list[str]) -> None:
    library.restrict(*restricted)

    library.media.replace_tag(TRIP, TagName("album", "trip_2"))

    assert library.restricted() == ["album:trip_2"]
    assert library.seen() == ["blue"]


def test_goes_with_a_deleted_album(library: Library) -> None:
    library.restrict("album:trip", "album:trip_2")

    library.media.replace_tag(TRIP, None)

    assert library.restricted() == ["album:trip_2"]


def test_a_pattern_stands_for_the_albums_there_are(library: Library) -> None:
    library.add_media("yellow", ("album:holiday",))

    library.restrict("album:trip*")

    assert library.restricted() == ["album:trip", "album:trip_2"]
    library.ids["grey"] = library.add_media("grey", ("album:trip_3",)).id
    assert library.seen() == ["blue", "grey"]

    library.restrict("album:*")

    assert library.restricted() == ["album:holiday", "album:trip", "album:trip_2", "album:trip_3"]


@pytest.mark.parametrize("unknown", ["album:tri", "album:journey*", "album:trip@sample_studio"])
def test_refuses_an_album_that_does_not_exist(library: Library, unknown: str) -> None:
    library.restrict("album:trip")

    problem = raised_problem(lambda: library.restrict("general:draft", unknown))

    assert (problem.status, problem.extra["errors"][0]["field"]) == (422, "body.restricted_tags.1")
    assert library.restricted() == ["album:trip"]


def test_albums_do_not_count_as_tags(library: Library) -> None:
    """Else limits given with album:* could not be saved again."""
    albums = AlbumsService(library.database)
    for number in range(60):
        albums.create(f"many_{number}")
    tags = [f"general:draft_{number}" for number in range(50)]

    library.restrict(*tags, "album:many*")
    assert len(library.restricted()) == 110
    library.restrict(*library.restricted())

    assert len(library.restricted()) == 110
    assert raised_problem(lambda: library.restrict(*tags, "general:one_more")).status == 422


def test_an_album_renamed_since_the_check_is_not_left_out(library: Library) -> None:
    checked = library.access.checked_limits(["album:trip"], None)
    library.restrict("album:trip_2")
    library.media.replace_tag(TRIP, JOURNEY)

    problem = raised_problem(lambda: library.auth.update_user(library.user.id, limits=checked))

    assert (problem.status, problem.code) == (422, "validation_error")
    assert library.restricted() == ["album:trip_2"]


def test_new_limits_take_the_place_of_the_old_ones(library: Library) -> None:
    library.restrict("album:trip", "album:trip_2")
    library.restrict("album:trip")
    assert library.restricted() == ["album:trip"]

    library.auth.update_user(library.user.id, limits=UserLimits())

    assert library.restricted() == [] and not library.restrictions().active


def test_is_each_users_own_and_goes_with_them(library: Library) -> None:
    limits = library.access.checked_limits(["album:trip"], None)
    other = library.auth.create_user("other_user", PASSWORD, limits=limits)
    admin = library.auth.create_user("admin_user", PASSWORD, Role.ADMIN, limits=limits)

    assert library.seen() == ["red", "green", "blue"]
    assert not library.media.is_visible(library.ids["red"], library.access.restrictions_for(other))
    assert library.media.is_visible(library.ids["red"], library.access.restrictions_for(admin))

    library.auth.delete_user(other.id)

    with library.database.session() as session:
        assert session.scalars(select(album_restriction.c.user_id)).all() == [admin.id]
        assert session.scalars(select(Album.tag).order_by(Album.tag)).all() == ["trip", "trip_2"]
