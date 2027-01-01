# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from functools import partial

from sqlalchemy import ColumnElement, Select, Subquery, and_, func, or_, select, true

from photobook_db.db import Database
from photobook_db.db.models import Album, MediaItem, album_media
from photobook_db.services.search._conditions import matching_condition
from photobook_db.services.search._meta_terms import SEARCH_ONLY_TAGS, media_with_several_items, meta_terms
from photobook_db.services.search._parser import All, parse_query
from photobook_db.services.tags import ALBUM_NAMESPACE, TagName, normalized_tag_name
from photobook_db.utils.cursor import decode_cursor, encode_cursor
from photobook_db.utils.problems import validation_error

DEFAULT_LIMIT = 100
MAX_LIMIT = 500

# What media are not searched by, and what a search for it is told
REFUSED_NAMESPACES = {
    ALBUM_NAMESPACE: "Photos and videos are not searched by album; meta:in_album finds those in any",
}


class Sort(StrEnum):
    TAKEN_AT = "taken_at"
    IMPORTED_AT = "imported_at"
    RANDOM = "random"
    ALBUM = "album"  # the album's own order, as its media were added or moved; only with an album


class MediaKind(StrEnum):
    IMAGE = "image"
    VIDEO = "video"


class Order(StrEnum):
    DESC = "desc"
    ASC = "asc"


@dataclass(frozen=True)
class SearchRequest:
    query: str = ""
    sort: Sort = Sort.TAKEN_AT
    order: Order = Order.DESC  # ignored for random
    seed: int | None = None  # required for random
    limit: int = DEFAULT_LIMIT
    cursor: str | None = None
    album: str | None = None
    media_kind: MediaKind | None = None  # None: both
    variants_of: int | None = None  # a media id: only this item and its variants


@dataclass(frozen=True)
class SearchPage:
    item_ids: list[int]
    next_cursor: str | None  # None on the last page


class SearchService:
    """Of the variants a search finds, it gives only the first: they show as one.
    Keyset pagination: pages continue after the last sort value and id, so they stay right as media are added.
    `hidden_albums` are the tags' names of albums that do not exist for the user (Restrictions.hidden_albums)."""

    def __init__(self, database: Database, namespace_names: Callable[[], Collection[str]]) -> None:
        self._database = database
        self._namespace_names = namespace_names

    def search(
        self, request: SearchRequest, visible_media: ColumnElement[bool], hidden_albums: Collection[str] = ()
    ) -> SearchPage:
        """Raises 400 invalid_query, 422 validation_error for a missing seed, a damaged cursor or sort=album without an
        album, or 422 invalid_tag for an album name the tag rules refuse."""
        tree = self._parsed(request.query)
        links = None if request.album is None else _album_links(request.album, hidden_albums)
        sort_key = _sort_key(request.sort, request.seed, links)
        descending = request.sort not in (Sort.RANDOM, Sort.ALBUM) and request.order == Order.DESC
        statement = _in_album(select(MediaItem.id, sort_key), links)
        conditions = [
            matching_condition(tree, meta_terms(visible_media, hidden_albums)), visible_media,
            _of_kind(request.media_kind), _in_media_of(request.variants_of, visible_media),
        ]
        statement = statement.where(*conditions, _is_first_variant(conditions))
        if request.cursor is not None:
            last_value, last_id = _page_end(request.cursor, request.sort)
            statement = statement.where(_after(sort_key, last_value, last_id, descending))

        directed = [key.desc() if descending else key.asc() for key in (sort_key, MediaItem.id)]
        statement = statement.order_by(*directed).limit(request.limit + 1)

        with self._database.session() as session:
            rows = session.execute(statement).all()

        page_rows = rows[: request.limit]
        has_next_page = len(rows) > request.limit
        next_cursor = _cursor_after(*page_rows[-1]) if has_next_page else None
        return SearchPage([item_id for item_id, _sort_value in page_rows], next_cursor)

    def count(
        self,
        query: str,
        visible_media: ColumnElement[bool],
        album: str | None = None,
        media_kind: MediaKind | None = None,
        hidden_albums: Collection[str] = (),
        variants_of: int | None = None,
    ) -> int:
        """Raises 400 invalid_query or 422 invalid_tag."""
        tree = self._parsed(query)
        links = None if album is None else _album_links(album, hidden_albums)
        statement = _in_album(select(func.count(MediaItem.id)), links)
        conditions = [
            matching_condition(tree, meta_terms(visible_media, hidden_albums)), visible_media,
            _of_kind(media_kind), _in_media_of(variants_of, visible_media),
        ]
        statement = statement.where(*conditions, _is_first_variant(conditions))
        with self._database.session() as session:
            return session.scalar(statement) or 0

    def search_only_tags(
        self, visible_media: ColumnElement[bool], hidden_albums: Collection[str]
    ) -> dict[TagName, Callable[[], int]]:
        """The tags a search knows but no media item has, each with what counts the media it finds for the user"""
        return {
            tag: partial(self.count, str(tag), visible_media, hidden_albums=hidden_albums) for tag in SEARCH_ONLY_TAGS
        }

    def _parsed(self, query: str) -> All:
        return parse_query(query, self._namespace_names(), refused_prefixes=REFUSED_NAMESPACES)


def _of_kind(media_kind: MediaKind | None) -> ColumnElement[bool]:
    return true() if media_kind is None else MediaItem.media_kind == media_kind.value


def _in_media_of(item_id: int | None, visible_media: ColumnElement[bool]) -> ColumnElement[bool]:
    """Nothing for an item the user cannot see: its variants would tell that it exists."""
    if item_id is None:
        return true()

    # Its own look at the media_item table, not the search's row
    media_id = select(MediaItem.media_id).where(MediaItem.id == item_id, visible_media).correlate(None)
    return MediaItem.media_id == media_id.scalar_subquery()


def _album_links(album: str, hidden_albums: Collection[str]) -> Subquery:
    return (
        select(album_media.c.media_id, album_media.c.position)
        .join(Album, Album.id == album_media.c.album_id)
        .where(Album.tag == normalized_tag_name(album), Album.tag.not_in(hidden_albums))
        .subquery()
    )


def _in_album(statement: Select, links: Subquery | None) -> Select:
    return statement if links is None else statement.join(links, links.c.media_id == MediaItem.media_id)


def _is_first_variant(conditions: list[ColumnElement[bool]]) -> ColumnElement[bool]:
    """The first of its variants among those that meet the conditions; so is an item without variants. An album has all
    variants of a media, so it is no condition; nor is a page's own: a variant of an earlier page must not come
    again."""
    # Rank 0 always is the first: only media with others need a look
    place = func.row_number().over(partition_by=MediaItem.media_id, order_by=MediaItem.rank)
    with_others = MediaItem.media_id.in_(media_with_several_items())
    found = select(MediaItem.id, place.label("place")).where(with_others, *conditions)
    found = found.subquery("found_variants")
    return or_(MediaItem.rank == 0, MediaItem.id.in_(select(found.c.id).where(found.c.place == 1)))


def _sort_key(sort: Sort, seed: int | None, links: Subquery | None) -> ColumnElement:
    if sort == Sort.ALBUM:
        if links is None:
            raise validation_error("query.sort", "sort=album needs an album: the order is the album's own.")

        return links.c.position

    if sort == Sort.RANDOM:
        if seed is None:
            raise validation_error("query.seed", "Required for sort=random; the same seed gives the same order.")

        return func.shuffled_position(seed, MediaItem.id)  # registered on every database connection

    return MediaItem.taken_at if sort == Sort.TAKEN_AT else MediaItem.imported_at


def _after(key: ColumnElement, last_value: datetime | int, last_id: int, descending: bool) -> ColumnElement[bool]:
    if descending:
        return or_(key < last_value, and_(key == last_value, MediaItem.id < last_id))

    return or_(key > last_value, and_(key == last_value, MediaItem.id > last_id))


def _cursor_after(item_id: int, sort_value: datetime | int) -> str:
    """{"v": <last sort value>, "id": <last id>}, as the API documents it; for album order "v" is the position in the
    album."""
    return encode_cursor({
        "v": sort_value.isoformat() if isinstance(sort_value, datetime) else sort_value,
        "id": item_id,
    })


def _page_end(cursor: str, sort: Sort) -> tuple[datetime | int, int]:
    try:
        content = decode_cursor(cursor)
        item_id = content["id"]
        value = content["v"]
        if not isinstance(item_id, int):
            raise ValueError

        if sort in (Sort.RANDOM, Sort.ALBUM):
            if not isinstance(value, int):
                raise ValueError

            return value, item_id

        return datetime.fromisoformat(value), item_id
    except (ValueError, TypeError, KeyError):
        raise validation_error("query.cursor", "Use next_cursor of the previous page, with the same sort.") from None
