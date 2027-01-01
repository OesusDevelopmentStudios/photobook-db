# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Albums' names and own tags, and what becomes of them when the album: tag changes."""

import pytest

from photobook_db.services.albums import ALBUM_NAME_MAX_LENGTH, AUTOMATIC_RATING, AlbumsService
from photobook_db.services.tags import TagName

from ...helpers import raised_problem
from ..media.origins_library import Library


@pytest.fixture
def albums(library: Library) -> AlbumsService:
    """With the album florida_2015"""
    library.add_media("red", ("album:florida_2015",))
    return AlbumsService(library.database)


def tags_of(albums: AlbumsService, tag: str) -> list[str]:
    return [str(one) for one in albums.details(tag).tags]


def test_albums_have_namespaces_of_their_own(albums: AlbumsService) -> None:
    namespaces = {namespace.name: namespace for namespace in albums.namespaces()}

    assert list(namespaces) == ["category", "general", "meta", "copyright"]
    assert namespaces["category"].allowed_values == ("comic", "friends_and_family", "portfolio")
    assert [name for name, namespace in namespaces.items() if namespace.single_value] == ["category"]
    assert [name for name, namespace in namespaces.items() if not namespace.user_editable] == ["meta"]


def test_a_new_album_tag_brings_an_album(library: Library, albums: AlbumsService) -> None:
    library.tag_admin.create_tag("album:garden")  # by the admin; florida_2015 came with a photo

    assert (albums.details("florida_2015").name, albums.details("garden").name) == ("florida 2015", "garden")
    assert albums.details("Florida 2015").tag == "florida_2015"  # as typed
    assert raised_problem(lambda: albums.details("nowhere")).status == 404


def test_albums_may_share_a_name(library: Library, albums: AlbumsService) -> None:
    library.tag_admin.create_tag("album:florida_2019")

    for tag in ("florida_2015", "florida_2019"):
        assert albums.change(tag, name="  Family vacation, Florida ").name == "Family vacation, Florida"


@pytest.mark.parametrize("name", ["", "   ", "x" * (ALBUM_NAME_MAX_LENGTH + 1), "two\nlines"])
def test_refuses_a_name_that_is_none(albums: AlbumsService, name: str) -> None:
    problem = raised_problem(lambda: albums.change("florida_2015", name=name, add_tags=["sunny"]))

    assert (problem.status, problem.extra["errors"][0]["field"]) == (422, "body.name")
    assert tags_of(albums, "florida_2015") == []


def test_changes_an_albums_tags(albums: AlbumsService) -> None:
    albums.change("florida_2015", add_tags=["Sunny Days", "category:comic", "copyright:sample_studio", "sunny_days"])
    assert tags_of(albums, "florida_2015") == ["category:comic", "copyright:sample_studio", "general:sunny_days"]

    albums.change("florida_2015", add_tags=["category:portfolio"], remove_tags=["sunny_days", "never_there"])

    assert tags_of(albums, "florida_2015") == ["category:portfolio", "copyright:sample_studio"]  # one category


@pytest.mark.parametrize(
    ("add", "remove", "code"),
    [
        (["category:novel"], [], "invalid_tag"),
        (["a|b"], [], "invalid_tag"),
        (["hero@sample_studio"], [], "invalid_tag"),  # albums' tags have no owners
        (["meta:2015"], [], "tag_read_only"),
        ([], ["meta:2015"], "tag_read_only"),
    ],
)
def test_a_refused_tag_changes_nothing(albums: AlbumsService, add: list[str], remove: list[str], code: str) -> None:
    change = {"name": "Florida", "add_tags": ["sunny", *add], "remove_tags": remove}

    problem = raised_problem(lambda: albums.change("florida_2015", **change))

    assert (problem.status, problem.code) == (422, code)
    assert albums.details("florida_2015").name == "florida 2015" and tags_of(albums, "florida_2015") == []


def test_one_unknown_album_keeps_the_others_as_they_are(albums: AlbumsService) -> None:
    before = albums.all_details()

    problem = raised_problem(lambda: albums.change_many(["florida_2015", "nowhere"], "private", ["summer"]))

    assert (problem.status, problem.code) == (404, "not_found")
    assert albums.all_details() == before


def test_the_medias_tags_and_the_albums_are_apart(library: Library, albums: AlbumsService) -> None:
    albums.change("florida_2015", add_tags=["only_albums"])

    assert not library.tags.tag_exists(TagName("general", "only_albums"))
    assert library.tags.fixed_values()["category"] == ["photo", "artwork"]


def test_a_renamed_tag_takes_the_album_along(library: Library, albums: AlbumsService) -> None:
    albums.change("florida_2015", name="Family vacation", add_tags=["sunny"])
    before = albums.details("florida_2015")

    library.rename("album:florida_2015", "album:florida")

    assert raised_problem(lambda: albums.details("florida_2015")).status == 404
    after = albums.details("florida")
    assert (after.name, after.tags, after.created_at) == ("Family vacation", before.tags, before.created_at)


def test_a_name_nobody_chose_follows_the_tag(library: Library, albums: AlbumsService) -> None:
    library.rename("album:florida_2015", "album:key_west")

    assert albums.details("key_west").name == "key west"


def test_a_merged_album_adds_its_tags(library: Library, albums: AlbumsService) -> None:
    library.add_media("green", ("album:trip",))
    albums.change("florida_2015", name="Florida", add_tags=["category:comic", "sunny", "beach"])
    albums.change("trip", name="The trip", add_tags=["category:portfolio", "sunny", "long"])

    library.rename("album:florida_2015", "album:trip")

    assert albums.details("trip").name == "The trip"
    assert tags_of(albums, "trip") == ["category:portfolio", "general:beach", "general:long", "general:sunny"]


def test_a_merge_fills_a_one_tag_namespace_that_was_empty(library: Library, albums: AlbumsService) -> None:
    library.add_media("green", ("album:trip",))
    albums.change("florida_2015", add_tags=["category:comic"])

    library.rename("album:florida_2015", "album:trip")

    assert tags_of(albums, "trip") == ["category:comic"]


def test_an_album_goes_with_its_last_media(library: Library, albums: AlbumsService) -> None:
    first, last = (library.add_media(colour, ("album:trip", "album:zoo")).id for colour in ("green", "blue"))
    albums.change("trip", name="The trip", rating="private", add_tags=["sunny"])

    library.change(first, remove=("album:trip", "album:zoo"))
    assert albums.details("trip").name == "The trip"

    library.change(last, remove=("album:trip",))
    assert sorted(albums.all_details()) == ["florida_2015", "zoo"]

    library.change(last, add=("album:trip",))
    album = albums.details("trip")
    assert (album.name, album.rating, album.tags) == ("trip", "public", ())  # a new one


def test_a_new_album_waits_for_its_first_media(library: Library, albums: AlbumsService) -> None:
    albums.create("garden", "The garden")
    item = library.add_media("green", ("album:trip",)).id

    library.change(item, remove=("album:trip",))

    assert sorted(albums.all_details()) == ["florida_2015", "garden"]


def test_a_deleted_tag_deletes_the_album(library: Library, albums: AlbumsService) -> None:
    albums.change("florida_2015", name="Florida", add_tags=["sunny"])
    library.tag_admin.delete_tag(TagName("album", "florida_2015"), None)
    library.add_media("green", ("album:florida_2015",))

    assert albums.details("florida_2015").name == "florida 2015"  # a new one
    assert tags_of(albums, "florida_2015") == []


def rating_of(albums: AlbumsService, tag: str) -> tuple[str | None, bool]:
    album = albums.details(tag)
    return album.rating, album.rating_is_chosen


def test_an_album_is_as_strict_as_its_strictest_item(library: Library, albums: AlbumsService) -> None:
    assert rating_of(albums, "florida_2015") == ("public", False)

    strict = library.add_media("green", ("album:florida_2015", "rating:private")).id
    assert rating_of(albums, "florida_2015") == ("private", False)

    library.change(strict, add=("rating:public",))
    assert rating_of(albums, "florida_2015") == ("public", False)


def test_a_chosen_rating_stays_until_taken_off(library: Library, albums: AlbumsService) -> None:
    albums.change("florida_2015", rating="private")
    assert rating_of(albums, "florida_2015") == ("private", True)

    albums.change("florida_2015", name="Florida")  # keeps it
    library.rename("rating:private", "rating:family")
    assert rating_of(albums, "florida_2015") == ("family", True)

    albums.change("florida_2015", rating=AUTOMATIC_RATING)
    assert rating_of(albums, "florida_2015") == ("public", False)


def test_a_chosen_rating_that_is_deleted_becomes_the_next_stricter(library: Library, albums: AlbumsService) -> None:
    albums.change("florida_2015", rating="public")

    library.tag_admin.delete_tag(TagName("rating", "public"), None)

    assert rating_of(albums, "florida_2015") == ("private", True)


def test_an_album_without_media_has_no_rating(library: Library, albums: AlbumsService) -> None:
    library.tag_admin.create_tag("album:empty")

    assert rating_of(albums, "empty") == (None, False)
    problem = raised_problem(lambda: albums.change("empty", rating="secret"))
    assert problem.extra["errors"] == [{"field": "body.rating", "message": "One of: public, private"}]


@pytest.mark.parametrize(
    ("merged", "kept", "rating"),
    [
        ("private", None, ("private", True)),  # its items were hidden with it: they stay so
        ("public", "private", ("private", True)),
        ("public", None, ("public", False)),
        (None, "private", ("private", True)),
        ("private", "public", ("private", True)),
    ],
)
def test_a_merged_album_is_as_strict_as_the_stricter_one(
    library: Library, albums: AlbumsService, merged: str | None, kept: str | None, rating: tuple[str, bool]
) -> None:
    library.add_media("green", ("album:trip",))
    albums.change("florida_2015", rating=merged)
    albums.change("trip", rating=kept)

    library.rename("album:florida_2015", "album:trip")

    assert rating_of(albums, "trip") == rating


def test_an_empty_album_merged_into_an_empty_one_passes_its_rating_on(library: Library, albums: AlbumsService) -> None:
    library.tag_admin.create_tag("album:trip")
    library.tag_admin.create_tag("album:journey")
    albums.change("trip", rating="private")

    library.rename("album:trip", "album:journey")

    assert rating_of(albums, "journey") == ("private", True)


def test_a_new_album_leaves_one_of_that_tag_alone(albums: AlbumsService) -> None:
    problem = raised_problem(lambda: albums.create("Florida 2015", "Another"))

    assert (problem.status, problem.code) == (409, "album_exists")
    assert albums.details("florida_2015").name == "florida 2015"
