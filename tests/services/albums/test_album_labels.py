# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Albums of the same name get beside it what tells them apart, and no more."""

from datetime import datetime

import pytest
from sqlalchemy import update

from photobook_db.db.models import MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.services.album_library import AlbumLabel, AlbumLibrary, UserAlbum
from photobook_db.services.albums import AlbumsService, AuthorChoice
from photobook_db.services.search import TagMatch

from ...helpers import album_id
from ..media.origins_library import Library

EVERYTHING = Restrictions([])
NAME_ONLY = AlbumLabel()


class Albums:
    """All are called "Sketches", unless a test names another."""

    def __init__(self, library: Library) -> None:
        self._library = library
        service = AlbumsService(library.database)
        self.library = AlbumLibrary(library.database, service, library.tags, library.tag_admin)
        self._colours = iter(["red", "green", "blue", "yellow", "grey", "teal"])

    def add(
        self, tag: str, *tags: str, name: str = "Sketches", year: int = 2024, category: str | None = None
    ) -> None:
        """With one photo, which has these tags"""
        self.library.create(tag, name, None, [f"category:{category}"] if category else [], EVERYTHING)
        self.fill(tag, *tags, year=year)

    def fill(self, tag: str, *tags: str, year: int = 2024) -> None:
        item_id = self._library.add_media(next(self._colours), (f"album:{tag}", *tags)).id
        with self._library.database.session() as session:
            session.execute(update(MediaItem).where(MediaItem.id == item_id).values(taken_at=datetime(year, 5, 1)))
            session.commit()

    def id(self, tag: str) -> int:
        return album_id(self._library.database, tag)

    def change(self, tag: str, **changes: object) -> UserAlbum:
        return self.library.change(self.id(tag), EVERYTHING, 0, **changes)

    def labels(self, restrictions: Restrictions = EVERYTHING) -> dict[str, AlbumLabel]:
        """The same in the list, for each, and for several at once"""
        listed = {album.details.tag: album.label for album in self.library.list_albums(restrictions)}
        assert {tag: self.library.album(self.id(tag), restrictions).label for tag in listed} == listed
        together = self.library.change_many([self.id(tag) for tag in listed], restrictions)
        assert {album.details.tag: album.label for album in together} == listed
        return listed


@pytest.fixture
def albums(library: Library) -> Albums:
    return Albums(library)


def test_a_name_of_its_own_needs_nothing(albums: Albums) -> None:
    albums.add("one", "author:ann", category="comic")
    albums.add("two", "author:ann", name="Holiday")

    assert albums.labels() == {"one": NAME_ONLY, "two": NAME_ONLY}


def test_authors_come_first_then_the_year(albums: Albums) -> None:
    albums.add("one", "author:ann", category="comic")
    albums.add("two", "author:bob", year=2024, category="comic")
    albums.add("three", "author:bob", year=2025)
    albums.add("four", name="SKETCHES")  # without an author

    assert albums.labels() == {
        "one": AlbumLabel(("ann",)),
        "two": AlbumLabel(("bob",), 2024),
        "three": AlbumLabel(("bob",), 2025),
        "four": NAME_ONLY,
    }


def test_the_category_comes_last(albums: Albums) -> None:
    albums.add("one", "author:ann", category="comic")
    albums.add("two", "author:ann", category="portfolio")
    albums.add("three", "author:ann")
    albums.add("four", "author:ann", year=2025, category="comic")

    assert albums.labels() == {
        "one": AlbumLabel(("ann",), 2024, "comic"),
        "two": AlbumLabel(("ann",), 2024, "portfolio"),
        "three": AlbumLabel(("ann",), 2024),
        "four": AlbumLabel(("ann",), 2025),
    }


def test_all_authors_count(albums: Albums) -> None:
    albums.add("one", "author:ann", "author:bob")
    albums.add("two", "author:ann")
    albums.add("three", "author:cleo")
    albums.change("three", authors=AuthorChoice(("bob", "ann")))

    assert albums.labels() == {
        "one": AlbumLabel(("ann", "bob"), 2024),
        "two": AlbumLabel(("ann",)),
        "three": AlbumLabel(("ann", "bob"), 2024),
    }


def test_the_year_is_that_of_the_oldest_media(albums: Albums) -> None:
    albums.add("one", year=2025)
    albums.add("two", year=2025)
    albums.fill("one", year=2019)

    assert albums.labels() == {"one": AlbumLabel(year=2019), "two": AlbumLabel(year=2025)}


@pytest.mark.parametrize("hidden", [TagMatch("album", "two"), TagMatch("general", "draft")])
def test_nothing_tells_of_an_album_the_user_does_not_see(albums: Albums, hidden: TagMatch) -> None:
    albums.add("one", "author:ann")
    albums.add("two", "author:bob", "draft")

    assert albums.labels(Restrictions([hidden])) == {"one": NAME_ONLY}
    assert albums.labels() == {"one": AlbumLabel(("ann",)), "two": AlbumLabel(("bob",))}


def test_nothing_tells_of_media_the_user_does_not_see(albums: Albums) -> None:
    for tag, author in (("one", "ann"), ("two", "bob")):
        albums.add(tag, year=2024)
        albums.fill(tag, f"author:{author}", "draft", year=2001 if author == "ann" else 2002)

    assert albums.labels()["one"] == AlbumLabel(("ann",))
    label = albums.labels(Restrictions([TagMatch("general", "draft")]))["one"]
    assert label == AlbumLabel((), 2024)


def test_a_search_does_not_change_a_label(albums: Albums) -> None:
    albums.add("one", "author:ann", category="comic")
    albums.add("two", "author:bob")

    [found] = albums.library.list_albums(EVERYTHING, "category:comic")

    assert found.label == AlbumLabel(("ann",))


def test_an_empty_album_does_not_count(albums: Albums) -> None:
    """It is not listed, so there is nothing to mix up; on its own page it is told from the others."""
    albums.add("one", "author:ann")
    albums.library.create("new", "Sketches", None, [], EVERYTHING, AuthorChoice(("bob",)))

    assert albums.labels() == {"one": NAME_ONLY}
    assert albums.library.album(albums.id("new"), EVERYTHING).label == AlbumLabel(("bob",))
    [new] = albums.library.change_many([albums.id("new")], EVERYTHING)
    assert new.label == AlbumLabel(("bob",))


def test_a_new_name_brings_a_new_label(albums: Albums) -> None:
    albums.add("one", "author:ann")
    albums.add("two", "author:bob", name="Holiday")

    assert albums.change("two", name="sketches").label == AlbumLabel(("bob",))
    assert albums.change("two", name="Holiday").label == NAME_ONLY
