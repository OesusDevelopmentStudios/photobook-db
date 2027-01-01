# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Albums that look the same: a user merges them, or says that they are different ones."""

import pytest
from sqlalchemy import select

from photobook_db.db.models import album_distinct
from photobook_db.services.access import Restrictions
from photobook_db.services.album_library import AlbumLibrary, UserAlbum
from photobook_db.services.albums import AlbumsService
from photobook_db.services.auth import UserLimits
from photobook_db.services.search import SearchRequest, SearchService, Sort, TagMatch

from ...helpers import PASSWORD, album_id, raised_problem
from ..media.origins_library import Library

EVERYTHING = Restrictions([])
NO_DRAFTS = Restrictions([TagMatch("general", "draft")])


class Albums:
    """one, two and three are called "Sketches", each with a photo of ann; other is "Holiday"."""

    def __init__(self, library: Library) -> None:
        self._library = library
        self.service = AlbumsService(library.database)
        self.library = AlbumLibrary(library.database, self.service, library.tags, library.tag_admin)
        self.user_id = library.auth.create_user("example_user", PASSWORD).id
        self.photos: dict[str, int] = {}
        for tag, colour in (("one", "red"), ("two", "green"), ("three", "blue"), ("other", "grey")):
            self.library.create(tag, "Holiday" if tag == "other" else "Sketches", None, [], EVERYTHING)
            self.photos[tag] = library.add_media(colour, (f"album:{tag}", "author:ann")).id

    def id(self, tag: str) -> int:
        return album_id(self._library.database, tag)

    def album(self, tag: str, restrictions: Restrictions = EVERYTHING) -> UserAlbum:
        return self.library.album(self.id(tag), restrictions)

    def change(self, tag: str, **changes: object) -> UserAlbum:
        return self.library.change(self.id(tag), EVERYTHING, self.user_id, **changes)

    def merge(self, tag: str, other: str, restrictions: Restrictions = EVERYTHING) -> UserAlbum:
        return self.library.merge(self.id(tag), self.id(other), restrictions, self.user_id)

    def keep_both(self, tag: str, other: str, restrictions: Restrictions = EVERYTHING) -> None:
        self.library.keep_both(self.id(tag), self.id(other), restrictions)

    def limit(self, max_rating: str) -> Restrictions:
        """What the user sees up to that rating"""
        auth, access = self._library.auth, self._library.access
        auth.update_user(self.user_id, limits=UserLimits(max_rating=max_rating))
        [user] = [one for one in auth.list_users() if one.id == self.user_id]
        return access.restrictions_for(user)

    def alike(self, restrictions: Restrictions = EVERYTHING) -> dict[str, tuple[str, ...]]:
        """The same in the list and for each; by tag"""
        listed = self.library.list_albums(restrictions)
        assert [self.library.album(one.details.id, restrictions).looks_like for one in listed] == [
            one.looks_like for one in listed
        ]
        tags = {one.details.id: one.details.tag for one in listed}
        return {one.details.tag: tuple(sorted(tags[other] for other in one.looks_like))
                for one in listed if one.looks_like}

    def order(self, tag: str) -> list[int]:
        search = SearchService(self._library.database, self._library.tags.namespace_names)
        request = SearchRequest("", album=self.id(tag), sort=Sort.ALBUM)
        return search.search(request, EVERYTHING.visible_media_filter()).item_ids


@pytest.fixture
def albums(library: Library) -> Albums:
    return Albums(library)


def test_those_that_nothing_tells_apart_look_the_same(library: Library, albums: Albums) -> None:
    assert albums.alike() == {"one": ("three", "two"), "two": ("one", "three"), "three": ("one", "two")}

    albums.change("three", add_tags=["category:comic"])
    library.add_media("yellow", ("album:two", "author:bob", "draft"))

    assert albums.alike() == {}
    assert albums.alike(NO_DRAFTS) == {"one": ("two",), "two": ("one",)}


def test_keep_both_is_for_everyone_and_for_these_two_only(library: Library, albums: Albums) -> None:
    for _ in range(2):  # the second time changes nothing
        albums.keep_both("two", "one")

    for restrictions in (EVERYTHING, NO_DRAFTS):
        assert albums.alike(restrictions) == {"one": ("three",), "two": ("three",), "three": ("one", "two")}
    assert albums.album("one").label.authors == ("ann",)  # the label stays

    albums.change("one", new_tag="first")
    assert albums.alike()["first"] == ("three",)


def test_keep_both_is_forgotten_with_one_of_the_two(library: Library, albums: Albums) -> None:
    albums.keep_both("one", "two")
    albums.keep_both("two", "other")

    albums.merge("three", "one")
    assert albums.alike() == {"three": ("two",), "two": ("three",)}

    library.change(albums.photos["two"], remove=("album:two",))
    with library.database.session() as session:
        assert session.execute(select(album_distinct)).all() == []


def test_a_merge_moves_everything_into_the_one_that_stays(albums: Albums) -> None:
    albums.change("one", add_tags=["category:comic", "sunny"])
    albums.change("two", name="Other sketches", add_tags=["category:portfolio", "warm"])

    merged = albums.merge("one", "two")

    assert (merged.details.tag, merged.details.name, merged.media.count) == ("one", "Sketches", 2)
    assert [str(tag) for tag in merged.details.tags] == [
        "category:comic", "general:sunny", "general:warm", "meta:2024",
    ]
    assert albums.order("one") == [albums.photos["one"], albums.photos["two"]]
    assert raised_problem(lambda: albums.album("two")).status == 404


def test_a_merge_takes_along_what_the_user_does_not_see(library: Library, albums: Albums) -> None:
    library.add_media("yellow", ("album:two", "draft"))

    assert albums.merge("one", "two", NO_DRAFTS).media.count == 2
    assert albums.album("one").media.count == 3


def test_refuses_a_merge_that_hides_the_album_from_the_user(library: Library, albums: Albums) -> None:
    """two is open to all, though it has a private photo; with it, one would be private."""
    library.add_media("yellow", ("album:two", "rating:private"))
    albums.service.change("two", rating="public")
    public_only = albums.limit("public")
    before = albums.service.all_details()

    problem = raised_problem(lambda: albums.merge("one", "two", public_only))

    assert (problem.status, problem.code) == (409, "album_too_strict")
    assert albums.service.all_details() == before
    assert albums.order("one") == [albums.photos["one"]]

    assert albums.merge("two", "one", public_only).details.rating == "public"  # the chosen one stays


@pytest.mark.parametrize("act", ["merge", "keep_both"])
def test_refuses_albums_that_are_not_two_the_user_sees(library: Library, albums: Albums, act: str) -> None:
    no_two = Restrictions([TagMatch("album", "two")])

    def refused(tag: str, other: str) -> tuple[int, str]:
        problem = raised_problem(lambda: getattr(albums, act)(tag, other, no_two))
        return problem.status, problem.code

    for other in ("two", "nowhere"):
        assert refused("one", other) == refused(other, "one") == (404, "not_found")
    assert refused("one", "one") == (422, "validation_error")
    assert len(albums.alike()) == 3
