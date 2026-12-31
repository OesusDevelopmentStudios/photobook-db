# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album is as strict as its strictest photo or video, unless a rating was chosen for it."""

from sqlalchemy import Subquery, func, select
from sqlalchemy.orm import Session, aliased

from photobook_db.db.models import NOT_DELETED, Album, MediaItem, Tag, album_media, item_tag

_Chosen = aliased(Tag, name="chosen_rating")


def album_levels(session: Session, album_id: int | None = None) -> dict[str, int | None]:
    """By Album.tag; of one album, or of all. None for one without media or a chosen rating."""
    strictest = _strictest_of_media(album_id)
    query = (
        select(Album.tag, func.coalesce(_Chosen.level, strictest.c.level))
        .outerjoin(_Chosen, _Chosen.id == Album.rating_id)
        .outerjoin(strictest, strictest.c.album_id == Album.id)
    )
    if album_id is not None:
        query = query.where(Album.id == album_id)

    return dict(session.execute(query).all())


def album_level(session: Session, album_id: int) -> int | None:
    [level] = album_levels(session, album_id).values()
    return level


def stricter_albums(session: Session, level: int) -> frozenset[str]:
    """Album.tag of the albums above a level. One without media is as open as can be: whoever took its
    last one out can put one in again."""
    return frozenset(name for name, own in album_levels(session).items() if own is not None and own > level)


def media_level(session: Session, album_id: int) -> int | None:
    """What the album's level is without a chosen rating"""
    return session.scalar(select(_strictest_of_media(album_id).c.level))


def _strictest_of_media(album_id: int | None) -> Subquery:
    links = album_media.c
    rating = aliased(Tag, name="media_rating")
    query = (
        select(links.album_id, func.max(rating.level).label("level"))
        # Not the plain column: SQLite would go through the tags of all items, not only of those in albums
        .join(MediaItem, MediaItem.media_id == links.media_id + 0)
        .join(item_tag, item_tag.c.item_id == MediaItem.id)
        .join(rating, rating.id == item_tag.c.tag_id)
        .where(rating.level.is_not(None), NOT_DELETED)
        .group_by(links.album_id)
    )
    if album_id is not None:
        query = query.where(links.album_id == album_id)

    return query.subquery("strictest")
