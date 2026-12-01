# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album keeps its own order: positions on its links, a new item at the end, kept through renames."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select, update

from photobook_db.db import Database
from photobook_db.db.models import Namespace, Tag, media_tag
from photobook_db.services.access import Restrictions
from photobook_db.services.media import MediaService, NewMedia
from photobook_db.services.search import SearchRequest, SearchService, Sort
from photobook_db.services.settings import SettingsService
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import TagName, TagsService

EVERYONE = Restrictions([])
TRIP = TagName("album", "trip")
HOLIDAY = TagName("album", "holiday")

BEACH = NewMedia(
    sha256="3fa2b1c9".ljust(64, "0"),
    storage_path="photo/beach.jpg",
    original_filename="beach.jpg",
    mime_type="image/jpeg",
    width=40,
    height=30,
    file_size=1234,
    taken_at=datetime(2024, 7, 14, 16, 2, 11),
    taken_at_source="exif",
    taken_at_utc_offset_minutes=None,
    imported_by_user_id=None,
)


@pytest.fixture
def tags(database: Database) -> TagsService:
    return TagsService(database, lambda: [])


@pytest.fixture
def media(database: Database, tags: TagsService, tmp_path: Path) -> MediaService:
    storage = StorageService(database, SettingsService(database), tmp_path / "library", tags.namespace_names)
    return MediaService(database, tags, storage)


@pytest.fixture
def search(database: Database, tags: TagsService) -> SearchService:
    return SearchService(database, tags.namespace_names)


def add(media: MediaService, number: int, tags: list[TagName]) -> int:
    new_media = replace(BEACH, sha256=f"{number:064x}", storage_path=f"photo/{number}.jpg")
    return media.create_media(new_media, tags).id


def in_album(search: SearchService, album: str) -> list[int]:
    request = SearchRequest(query="", album=album, sort=Sort.ALBUM)
    return search.search(request, EVERYONE.visible_media_filter()).media_ids


def positions(database: Database, tag: TagName) -> list[int | None]:
    tag_id = select(Tag.id).join(Namespace).where(Namespace.name == tag.namespace, Tag.name == tag.name)
    links = media_tag.c
    with database.session() as session:
        return list(session.scalars(
            select(links.position).where(links.tag_id == tag_id.scalar_subquery()).order_by(links.media_id)
        ))


def test_a_new_item_goes_to_the_end(media: MediaService, search: SearchService, database: Database) -> None:
    first, second = add(media, 1, [TRIP]), add(media, 2, [TagName("general", "summer")])

    media.change_tags(second, ["album:trip"], [], EVERYONE)
    third = add(media, 3, [TRIP, TagName("general", "summer")])

    assert in_album(search, "trip") == [first, second, third]
    assert positions(database, TRIP) == [1024, 2048, 3072]
    assert positions(database, TagName("general", "summer")) == [None, None]  # no album, no order


def test_taken_out_and_put_back_it_goes_to_the_end(media: MediaService, search: SearchService) -> None:
    first, second = add(media, 1, [TRIP]), add(media, 2, [TRIP])

    media.change_tags(first, [], ["album:trip"], EVERYONE)
    media.change_tags(first, ["album:trip"], [], EVERYONE)

    assert in_album(search, "trip") == [second, first]


def test_the_order_is_the_stored_one(media: MediaService, search: SearchService, database: Database) -> None:
    first, second, third = add(media, 1, [TRIP]), add(media, 2, [TRIP]), add(media, 3, [TRIP])
    with database.session() as session:
        session.execute(update(media_tag).where(media_tag.c.media_id == first).values(position=4000))
        session.commit()

    assert in_album(search, "trip") == [second, third, first]


def test_a_renamed_album_keeps_its_order(media: MediaService, search: SearchService, database: Database) -> None:
    first, second = add(media, 1, [TRIP]), add(media, 2, [TRIP])
    with database.session() as session:  # moved by the user: second first
        session.execute(update(media_tag).where(media_tag.c.media_id == second).values(position=512))
        session.commit()

    media.replace_tag(TRIP, TagName("album", "journey"))

    assert in_album(search, "journey") == [second, first]


def test_a_merged_album_follows_the_other_in_its_order(media: MediaService, search: SearchService) -> None:
    trip_first, trip_second = add(media, 1, [TRIP]), add(media, 2, [TRIP])
    holiday_first, both = add(media, 3, [HOLIDAY]), add(media, 4, [HOLIDAY, TRIP])

    media.replace_tag(TRIP, HOLIDAY)

    assert in_album(search, "holiday") == [holiday_first, both, trip_first, trip_second]


def test_an_album_renamed_into_another_namespace_leaves_no_order(media: MediaService, database: Database) -> None:
    add(media, 1, [TRIP])

    media.replace_tag(TRIP, TagName("general", "trip"))

    assert positions(database, TagName("general", "trip")) == [None]
