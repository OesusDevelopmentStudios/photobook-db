# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album's authors are those of its media, unless others are chosen."""

import pytest
from sqlalchemy import select

from photobook_db.db.models import Author, album_author
from photobook_db.services.access import Restrictions
from photobook_db.services.album_library import AlbumLibrary
from photobook_db.services.albums import AUTOMATIC_AUTHORS, AlbumsService, AuthorChoice
from photobook_db.services.media import VariantsService
from photobook_db.services.search import TagMatch
from photobook_db.services.tags import TagName

from ...helpers import PASSWORD, album_id, raised_problem
from ..media.origins_library import Library

EVERYTHING = Restrictions([])
NOT_BOB = Restrictions([TagMatch("author", "bob")])
NO_DRAFTS = Restrictions([TagMatch("general", "draft")])


class Albums(AlbumLibrary):
    def __init__(self, library: Library) -> None:
        super().__init__(library.database, AlbumsService(library.database), library.tags, library.tag_admin)
        self._library = library

    def id(self, tag: str) -> int:
        return album_id(self._library.database, tag)


@pytest.fixture
def albums(library: Library) -> Albums:
    """trip has media of ann, and a draft of bob; zoo has one of cleo"""
    library.add_media("red", ("album:trip", "author:ann"))
    library.add_media("green", ("album:trip", "author:bob", "draft"))
    library.add_media("blue", ("album:zoo", "author:cleo"))
    return Albums(library)


def choose(
    albums: Albums, *names: str, restrictions: Restrictions = EVERYTHING, album: str = "trip"
) -> tuple[str, ...]:
    return albums.change(albums.id(album), restrictions, 0, authors=AuthorChoice(names)).authors


def seen(albums: Albums, restrictions: Restrictions = EVERYTHING) -> dict[str, tuple[str, ...]]:
    """The same in the list and for each"""
    listed = {album.details.tag: album.authors for album in albums.list_albums(restrictions)}
    assert {tag: albums.album(albums.id(tag), restrictions).authors for tag in listed} == listed
    return listed


def test_are_those_of_its_media(library: Library, albums: Albums) -> None:
    assert seen(albums) == {"trip": ("ann", "bob"), "zoo": ("cleo",)}
    assert albums.album(albums.id("trip"), EVERYTHING).details.chosen_authors is None

    added = library.add_media("yellow", ("album:trip", "author:ann", "author:adam"))
    assert seen(albums)["trip"] == ("adam", "ann", "bob")

    user = library.auth.create_user("example_user", PASSWORD, may_delete_media=True)
    library.deletions.delete_media([added.id], user, EVERYTHING)
    assert seen(albums)["trip"] == ("ann", "bob")


@pytest.mark.parametrize("restrictions", [NOT_BOB, NO_DRAFTS])
def test_tell_of_no_media_the_user_does_not_see(albums: Albums, restrictions: Restrictions) -> None:
    assert seen(albums, restrictions)["trip"] == ("ann",)


def found(albums: Albums, query: str, restrictions: Restrictions = EVERYTHING) -> set[str]:
    return {album.details.tag for album in albums.list_albums(restrictions, query)}


@pytest.mark.parametrize(
    ("query", "tags"),
    [
        ("author:ann", {"trip"}),
        ("author:BOB", {"trip"}),
        ("author:ann,bob", {"trip"}),
        ("author:ann,cleo", set()),
        ("author:bob|cleo", {"trip", "zoo"}),
        ("author:cl*", {"zoo"}),
        ('author:"Cleo"', {"zoo"}),
        ("-author:ann", {"zoo"}),
        ("(rating:public,-author:cleo)", {"trip"}),
        ("author:an", set()),
        ("author:ann@sample_studio", set()),
        ("ann", set()),  # a general tag
        ('"ann"', set()),  # a name
    ],
)
def test_find_their_albums(albums: Albums, query: str, tags: set[str]) -> None:
    assert found(albums, query) == tags


@pytest.mark.parametrize("restrictions", [NOT_BOB, NO_DRAFTS])
def test_find_no_album_by_one_the_user_is_not_told(albums: Albums, restrictions: Restrictions) -> None:
    assert found(albums, "author:bob", restrictions) == set()
    assert found(albums, "-author:bob", restrictions) == {"trip", "zoo"}


def test_find_it_by_the_chosen_ones_only(albums: Albums) -> None:
    choose(albums, "cleo", "dora")

    assert found(albums, "author:dora") == {"trip"}
    assert found(albums, "author:cleo") == {"trip", "zoo"}
    assert found(albums, "author:ann") == set()

    choose(albums)
    assert found(albums, "-author:*") == {"trip"}


def test_an_empty_album_has_none(albums: Albums) -> None:
    assert albums.create("garden", None, None, [], EVERYTHING).authors == ()


def test_can_be_chosen_and_be_automatic_again(library: Library, albums: Albums) -> None:
    assert choose(albums, "Dora Example", "ann", "dora_example") == ("ann", "dora_example")  # dora is new

    library.add_media("yellow", ("album:trip", "author:adam"))
    assert seen(albums) == {"trip": ("ann", "dora_example"), "zoo": ("cleo",)}

    assert choose(albums, "cleo") == ("cleo",)

    changed = albums.change(albums.id("trip"), EVERYTHING, 0, authors=AUTOMATIC_AUTHORS)
    assert (changed.authors, changed.details.chosen_authors) == (("adam", "ann", "bob"), None)
    with library.database.session() as session:
        assert session.execute(select(album_author)).all() == []


def test_no_author_is_a_choice_too(albums: Albums) -> None:
    assert choose(albums) == ()
    assert seen(albums)["trip"] == ()


def test_other_changes_keep_the_choice(albums: Albums) -> None:
    choose(albums, "cleo")

    albums.change(albums.id("trip"), EVERYTHING, 0, new_tag="journey", name="Journey", add_tags=["sunny"])
    [changed] = albums.change_many([albums.id("journey")], EVERYTHING, add_tags=["warm"])

    assert changed.authors == seen(albums)["journey"] == ("cleo",)


def test_can_be_chosen_for_a_new_album(albums: Albums) -> None:
    album = albums.create("garden", None, None, [], EVERYTHING, AuthorChoice(("Ann",)))

    assert (album.authors, album.media) == (("ann",), None)


@pytest.mark.parametrize("name", ["", "a|b", "ann@sample_studio", "bob"])
def test_refuses_an_author_as_a_tag_would_be(library: Library, albums: Albums, name: str) -> None:
    """One the user is restricted from is refused as a malformed one, and nothing changes."""
    choice = AuthorChoice(("cleo", "new_author", name))
    changed = raised_problem(lambda: albums.change(albums.id("trip"), NOT_BOB, 0, new_tag="journey", authors=choice))
    created = raised_problem(lambda: albums.create("garden", None, None, [], NOT_BOB, choice))

    assert (changed.status, changed.code) == (created.status, created.code) == (422, "invalid_tag")
    assert seen(albums) == {"trip": ("ann", "bob"), "zoo": ("cleo",)}
    assert raised_problem(lambda: albums.album(albums.id("garden"), EVERYTHING)).status == 404
    with library.database.session() as session:
        assert "new_author" not in session.scalars(select(Author.name)).all()


def test_a_chosen_one_hidden_from_the_user_stays_and_is_not_told(albums: Albums) -> None:
    choose(albums, "ann", "bob")
    assert seen(albums, NOT_BOB)["trip"] == ("ann",)
    assert albums.album(albums.id("trip"), NOT_BOB).details.chosen_authors == ("ann",)

    assert choose(albums, "cleo", restrictions=NOT_BOB) == ("cleo",)

    assert seen(albums)["trip"] == ("bob", "cleo")


def test_follow_a_renamed_a_merged_and_a_deleted_author(library: Library, albums: Albums) -> None:
    choose(albums, "ann", "bob")
    choose(albums, "bob", album="zoo")

    library.rename("author:ann", "author:anna")
    assert seen(albums) == {"trip": ("anna", "bob"), "zoo": ("bob",)}

    library.media.replace_tag(TagName("author", "bob"), TagName("author", "anna"))
    assert seen(albums) == {"trip": ("anna",), "zoo": ("anna",)}

    library.media.replace_tag(TagName("author", "anna"), None)
    assert seen(albums) == {"trip": (), "zoo": ()}


def test_a_merged_album_keeps_its_own_choice(library: Library, albums: Albums) -> None:
    trip, zoo = TagName("album", "trip"), TagName("album", "zoo")
    choose(albums, "dora")

    library.media.replace_tag(trip, zoo)

    assert seen(albums) == {"zoo": ("ann", "bob", "cleo")}  # automatic, as before
    with library.database.session() as session:
        assert session.execute(select(album_author)).all() == []

    choose(albums, "dora", album="zoo")
    library.add_media("yellow", ("album:trip", "author:ann"))
    library.media.replace_tag(trip, zoo)
    assert seen(albums) == {"zoo": ("dora",)}


def test_linked_variants_bring_their_authors(library: Library, albums: Albums) -> None:
    alone = library.add_media("yellow", ("author:ann",)).id
    other = library.add_media("grey", ("album:zoo", "author:ann")).id

    VariantsService(library.database, library.media).link([alone, other], EVERYTHING)

    assert seen(albums)["zoo"] == ("ann", "cleo")
