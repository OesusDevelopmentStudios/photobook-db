# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album keeps its own order: positions on its links, a new media at the end, kept through renames. It
holds whole media: variants are in it together, at one place."""

from datetime import datetime

import pytest
from sqlalchemy import select, update

from photobook_db.db import Database
from photobook_db.db.models import Album, Media, MediaItem, Tag, album_media
from photobook_db.services.access import Restrictions
from photobook_db.services.albums._ratings import album_level
from photobook_db.services.auth import AuthService
from photobook_db.services.media import MediaService, VariantsService
from photobook_db.services.search import SearchRequest, SearchService, Sort, parse_query
from photobook_db.services.tags import TagName, TagsService

from ...helpers import PASSWORD, album_id, album_link, raised_problem
from .conftest import add

EVERYONE = Restrictions([])
TRIP = TagName("album", "trip")
HOLIDAY = TagName("album", "holiday")


class AlbumSearch:
    def __init__(self, database: Database, tags: TagsService) -> None:
        self._database = database
        self._search = SearchService(database, tags.namespace_names)

    def album_id(self, tag: str) -> int:
        return album_id(self._database, tag)

    def order(self, tag: str) -> list[int]:
        request = SearchRequest(query="", album=self.album_id(tag), sort=Sort.ALBUM)
        return self._search.search(request, EVERYONE.visible_media_filter()).item_ids


@pytest.fixture
def search(database: Database, tags: TagsService) -> AlbumSearch:
    return AlbumSearch(database, tags)


def in_album(search: AlbumSearch, tag: str) -> list[int]:
    return search.order(tag)


@pytest.fixture
def variants(database: Database, media: MediaService) -> VariantsService:
    return VariantsService(database, media)


def positions(database: Database, tag: TagName) -> list[int]:
    """By media id"""
    links = album_media.c
    with database.session() as session:
        return list(session.scalars(
            select(links.position)
            .join(Album, Album.id == links.album_id)
            .where(Album.tag == tag.name)
            .order_by(links.media_id)
        ))


def put_at(database: Database, item_id: int, position: int, album: str = "trip") -> None:
    with database.session() as session:
        session.execute(update(album_media).where(album_link(album, item_id)).values(position=position))
        session.commit()


def test_a_new_item_goes_to_the_end(media: MediaService, search: AlbumSearch, database: Database) -> None:
    first, second = add(media, 1, [TRIP]), add(media, 2, [TagName("general", "summer")])

    media.change_tags(second, ["album:trip"], [], EVERYONE)
    third = add(media, 3, [TRIP, TagName("general", "summer")])

    assert in_album(search, "trip") == [first, second, third]
    assert positions(database, TRIP) == [1024, 2048, 3072]


def test_taken_out_and_put_back_it_goes_to_the_end(media: MediaService, search: AlbumSearch) -> None:
    first, second = add(media, 1, [TRIP]), add(media, 2, [TRIP])

    media.change_tags(first, [], ["album:trip"], EVERYONE)
    media.change_tags(first, ["album:trip"], [], EVERYONE)

    assert in_album(search, "trip") == [second, first]


def test_the_order_is_the_stored_one(media: MediaService, search: AlbumSearch, database: Database) -> None:
    first, second, third = add(media, 1, [TRIP]), add(media, 2, [TRIP]), add(media, 3, [TRIP])
    put_at(database, first, 4000)

    assert in_album(search, "trip") == [second, third, first]


def test_a_renamed_album_keeps_its_order(media: MediaService, search: AlbumSearch, database: Database) -> None:
    first, second = add(media, 1, [TRIP]), add(media, 2, [TRIP])
    put_at(database, second, 512)  # moved by the user: second first

    media.replace_tag(TRIP, TagName("album", "journey"))

    assert in_album(search, "journey") == [second, first]


def test_a_merged_album_follows_the_other_in_its_order(media: MediaService, search: AlbumSearch) -> None:
    trip_second, trip_first = add(media, 1, [TRIP]), add(media, 2, [TRIP])
    media.move_in_album(search.album_id("trip"), [trip_first], trip_second, EVERYONE)
    holiday_first, both = add(media, 3, [HOLIDAY]), add(media, 4, [HOLIDAY, TRIP])

    media.replace_tag(TRIP, HOLIDAY)

    assert in_album(search, "holiday") == [holiday_first, both, trip_first, trip_second]


def album_of(media: MediaService, search: AlbumSearch, count: int, extra: list[TagName] | None = None) -> list[int]:
    return [add(media, number, [TRIP, *(extra or [])]) for number in range(1, count + 1)]


def test_moves_one_before_another(media: MediaService, search: AlbumSearch) -> None:
    a, b, c, d = album_of(media, search, 4)

    media.move_in_album(search.album_id("trip"), [d], b, EVERYONE)

    assert in_album(search, "trip") == [a, d, b, c]


def test_moves_several_in_the_given_order_to_the_end(media: MediaService, search: AlbumSearch) -> None:
    a, b, c, d = album_of(media, search, 4)

    media.move_in_album(search.album_id("trip"), [b, a], None, EVERYONE)

    assert in_album(search, "trip") == [c, d, b, a]


def test_what_the_user_cannot_see_keeps_its_neighbours(
    media: MediaService, search: AlbumSearch, tags: TagsService
) -> None:
    a = add(media, 1, [TRIP])
    private = add(media, 2, [TRIP, TagName("rating", "private")])
    b, c = add(media, 3, [TRIP]), add(media, 4, [TRIP])
    restricted = Restrictions([parse_query("rating:private", tags.namespace_names())])

    media.move_in_album(search.album_id("trip"), [c], a, restricted)

    assert in_album(search, "trip") == [c, a, private, b]  # still between a and b


def test_numbers_the_album_afresh_when_a_gap_runs_out(
    media: MediaService, search: AlbumSearch, database: Database
) -> None:
    a, b, c = album_of(media, search, 3)
    for item_id, position in ((a, 1), (b, 2), (c, 3)):  # neighbours with no room between them
        put_at(database, item_id, position)

    media.move_in_album(search.album_id("trip"), [c], b, EVERYONE)

    assert in_album(search, "trip") == [a, c, b]
    assert positions(database, TRIP) == [1024, 3072, 2048]  # by media id: a, b, c


@pytest.mark.parametrize(
    ("moved", "before", "status", "field"),
    [
        ([1, 1], None, 422, "body.media_ids"),
        ([1], 1, 422, "body.before_media_id"),
        ([99], None, 404, None),
        ([1], 99, 404, None),
    ],
    ids=["twice", "before itself", "not in the album", "before one not in the album"],
)
def test_refuses_a_move_that_makes_no_sense(
    media: MediaService, search: AlbumSearch, moved: list[int], before: int | None, status: int, field: str | None
) -> None:
    album_of(media, search, 2)

    problem = raised_problem(lambda: media.move_in_album(search.album_id("trip"), moved, before, EVERYONE))

    assert problem.status == status
    if field is not None:
        assert problem.extra["errors"][0]["field"] == field


def test_an_unknown_album_is_not_found(media: MediaService, search: AlbumSearch) -> None:
    (a,) = album_of(media, search, 1)

    assert raised_problem(lambda: media.move_in_album(search.album_id("nowhere"), [a], None, EVERYONE)).status == 404


def every_item(database: Database, album: str) -> list[int]:
    """In the album's order, those of a media in theirs"""
    with database.session() as session:
        in_album = select(MediaItem.id).join(album_media, album_media.c.media_id == MediaItem.media_id)
        in_album = in_album.join(Album, Album.id == album_media.c.album_id).where(Album.tag == album)
        return list(session.scalars(in_album.order_by(album_media.c.position, MediaItem.rank)))


def test_variants_go_into_an_album_and_out_of_it_together(
    media: MediaService, variants: VariantsService, database: Database
) -> None:
    before = add(media, 1, [TRIP])
    first, second = add(media, 2, []), add(media, 3, [])
    variants.link([first, second], EVERYONE)

    media.change_tags_of_many([second, first], ["album:trip"], [], EVERYONE)

    assert every_item(database, "trip") == [before, first, second]
    assert positions(database, TRIP) == [1024, 2048]
    assert TRIP in media.get_media(first).tags and TRIP in media.get_media(second).tags

    media.change_tags(first, [], ["album:trip"], EVERYONE)

    assert every_item(database, "trip") == [before]
    assert TRIP not in media.get_media(second).tags


def test_linked_ones_are_in_the_albums_of_each_at_the_first_of_their_places(
    media: MediaService, variants: VariantsService, database: Database
) -> None:
    late, early = add(media, 1, [HOLIDAY]), add(media, 2, [TRIP])
    between = add(media, 3, [TRIP, HOLIDAY])
    media.change_tags(late, ["album:trip"], [], EVERYONE)
    assert every_item(database, "trip") == [early, between, late]

    variants.link([late, early], EVERYONE)

    assert every_item(database, "trip") == [late, early, between]
    assert every_item(database, "holiday") == [late, early, between]
    assert media.get_media(late).tags == media.get_media(early).tags


def test_linking_does_not_change_an_album_last(
    media: MediaService, variants: VariantsService, database: Database
) -> None:
    added = select(album_media.c.added_at).join(Album, Album.id == album_media.c.album_id)
    first, second = add(media, 1, [TRIP]), add(media, 2, [HOLIDAY])
    with database.session() as session:
        before = session.scalars(added.order_by(Album.tag)).all()

    variants.link([first, second], EVERYONE)
    variants.unlink(second, EVERYONE)

    with database.session() as session:
        after = session.execute(select(Album.tag, album_media.c.added_at).join(album_media)).all()
    assert sorted(set(after)) == [("holiday", before[0]), ("trip", before[1])]


@pytest.mark.parametrize("has_room", [True, False])
def test_one_taken_out_of_its_variants_stays_right_behind_them(
    media: MediaService, variants: VariantsService, database: Database, has_room: bool
) -> None:
    first, second, after = (add(media, number, [TRIP]) for number in (1, 2, 3))
    variants.link([first, second], EVERYONE)
    if not has_room:
        put_at(database, first, 7)
        put_at(database, after, 8)

    variants.unlink(first, EVERYONE)

    assert every_item(database, "trip") == [second, first, after]
    assert len(set(positions(database, TRIP))) == 3


def test_variants_move_as_one(
    media: MediaService, variants: VariantsService, search: AlbumSearch, database: Database
) -> None:
    a, b, first, second = (add(media, number, [TRIP]) for number in (1, 2, 3, 4))
    variants.link([first, second], EVERYONE)

    media.move_in_album(search.album_id("trip"), [second, first], a, EVERYONE)
    assert every_item(database, "trip") == [first, second, a, b]

    media.move_in_album(search.album_id("trip"), [b], second, EVERYONE)
    assert every_item(database, "trip") == [b, first, second, a]

    media.move_in_album(search.album_id("trip"), [first, a, second], b, EVERYONE)  # at the first place it is given
    assert every_item(database, "trip") == [first, second, a, b]

    problem = raised_problem(lambda: media.move_in_album(search.album_id("trip"), [first], second, EVERYONE))
    assert (problem.status, problem.extra["errors"][0]["field"]) == (422, "body.before_media_id")


def test_joined_in_one_album_they_count_from_the_later_time(
    media: MediaService, variants: VariantsService, database: Database
) -> None:
    first, second = add(media, 1, [TRIP]), add(media, 2, [TRIP])
    with database.session() as session:
        for item_id, year in ((first, 2025), (second, 2026)):
            added = update(album_media).where(album_link("trip", item_id))
            session.execute(added.values(added_at=datetime(year, 1, 1)))
        session.commit()

    variants.link([first, second], EVERYONE)

    with database.session() as session:
        assert session.scalars(select(album_media.c.added_at)).all() == [datetime(2026, 1, 1)]


def test_linking_tells_of_new_albums(media: MediaService, variants: VariantsService) -> None:
    """A folder may be named after them."""
    alone, in_trip, both = add(media, 1, []), add(media, 2, [TRIP]), add(media, 3, [TRIP])
    told: list[int] = []
    media.add_listener(lambda _event, item_ids: told.extend(item_ids))

    variants.link([in_trip, both], EVERYONE)
    assert told == []

    variants.link([in_trip, alone], EVERYONE)
    assert told == [alone]


def test_taken_out_of_one_album_it_stays_in_the_others(media: MediaService) -> None:
    item = add(media, 1, [TRIP, HOLIDAY])

    media.change_tags(item, [], ["album:trip"], EVERYONE)

    assert [tag for tag in media.get_media(item).tags if tag.namespace == "album"] == [HOLIDAY]


def test_a_merged_album_that_is_as_strict_by_its_new_media_needs_no_rating(
    media: MediaService, database: Database
) -> None:
    add(media, 1, [TRIP, TagName("rating", "private")])
    add(media, 2, [HOLIDAY])
    with database.session() as session:
        private = session.scalars(select(Tag.id).where(Tag.name == "private", Tag.level.is_not(None))).one()
        session.execute(update(Album).where(Album.tag == "trip").values(rating_id=private))
        session.commit()

    media.replace_tag(TRIP, HOLIDAY)

    with database.session() as session:
        assert session.execute(select(Album.tag, Album.rating_id)).all() == [("holiday", None)]


def test_an_album_is_as_strict_as_its_strictest_variant(
    media: MediaService, variants: VariantsService, database: Database
) -> None:
    shown = add(media, 1, [TRIP])
    private = add(media, 2, [TagName("rating", "private")])
    with database.session() as session:
        assert album_level(session, session.scalar(select(Album.id))) == 0

    variants.link([shown, private], EVERYONE)

    with database.session() as session:
        [private_level] = session.scalars(select(Tag.level).where(Tag.name == "private", Tag.level.is_not(None)))
        assert album_level(session, session.scalar(select(Album.id))) == private_level > 0


def test_a_merge_joins_albums_that_differ(media: MediaService, variants: VariantsService, database: Database) -> None:
    kept, its_variant = add(media, 1, [TRIP]), add(media, 2, [TRIP])
    variants.link([kept, its_variant], EVERYONE)
    duplicate, left = add(media, 3, [HOLIDAY]), add(media, 4, [HOLIDAY])
    variants.link([duplicate, left], EVERYONE)
    user = AuthService(database).create_user("some_user", PASSWORD, may_delete_media=True)

    media.merge_duplicates(kept, [duplicate], {}, user)

    for item_id in (kept, its_variant, left):
        assert {TRIP, HOLIDAY} <= set(media.get_media(item_id).tags)
    with database.session() as session:
        assert len(session.scalars(select(Media.id)).all()) == 1
