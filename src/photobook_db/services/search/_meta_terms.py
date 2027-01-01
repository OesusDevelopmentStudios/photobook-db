# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The meta: tags that no media item has, as they depend on who searches: meta:in_album and meta:has_variants. They tell
of no album and no variant that is hidden from that user."""

from collections.abc import Collection

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.orm import aliased

from photobook_db.db.models import Album, MediaItem, album_media
from photobook_db.services.search._parser import TagMatch
from photobook_db.services.tags import META_NAMESPACE, TagName

IN_ALBUM = "in_album"
HAS_VARIANTS = "has_variants"
SEARCH_ONLY_TAGS = (TagName(META_NAMESPACE, IN_ALBUM), TagName(META_NAMESPACE, HAS_VARIANTS))


def is_search_only(match: TagMatch) -> bool:
    return TagName(match.namespace, match.name) in SEARCH_ONLY_TAGS


def meta_terms(visible_media: ColumnElement[bool], hidden_albums: Collection[str]) -> dict[str, ColumnElement[bool]]:
    """By name, which media items have it for the user"""
    return {
        IN_ALBUM: MediaItem.media_id.in_(_media_in_albums(hidden_albums)),
        HAS_VARIANTS: MediaItem.media_id.in_(_media_with_variants(visible_media)),
    }


def media_with_several_items() -> Select[tuple[int]]:
    """Hidden and deleted ones count too. Rank 0 always is the first, so only few are read."""
    other = aliased(MediaItem)
    return select(other.media_id).where(other.rank > 0)


def _media_in_albums(hidden_albums: Collection[str]) -> Select[tuple[int]]:
    albums = select(Album.id).where(Album.tag.not_in(hidden_albums))
    return select(album_media.c.media_id).where(album_media.c.album_id.in_(albums))


def _media_with_variants(visible_media: ColumnElement[bool]) -> Select[tuple[int]]:
    # A subquery of its own, as visible_media is about the media_item table, not about the search's row
    seen = (
        select(MediaItem.media_id)
        .where(MediaItem.media_id.in_(media_with_several_items()), visible_media)
        .group_by(MediaItem.media_id)
        .having(func.count() > 1)
        .subquery("media_with_variants")
    )
    return select(seen.c.media_id)
