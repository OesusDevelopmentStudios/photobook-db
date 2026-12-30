# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album is as strict as its strictest photo or video, unless a rating was chosen for it."""

from sqlalchemy import Subquery, func, select
from sqlalchemy.orm import Session, aliased

from photobook_db.db.models import NOT_DELETED, Album, MediaItem, Tag, item_tag

_Chosen = aliased(Tag, name="chosen_rating")


def album_levels(session: Session, tag_id: int | None = None) -> dict[str, int | None]:
    """By the name of the album: tag; of one album, or of all. None for one without media or a chosen rating."""
    strictest = _strictest_of_media(tag_id)
    query = (
        select(Tag.name, func.coalesce(_Chosen.level, strictest.c.level))
        .join(Album, Album.tag_id == Tag.id)
        .outerjoin(_Chosen, _Chosen.id == Album.rating_id)
        .outerjoin(strictest, strictest.c.tag_id == Album.tag_id)
    )
    if tag_id is not None:
        query = query.where(Album.tag_id == tag_id)

    return dict(session.execute(query).all())


def album_level(session: Session, tag_id: int) -> int | None:
    [level] = album_levels(session, tag_id).values()
    return level


def stricter_albums(session: Session, level: int) -> frozenset[str]:
    """The album: tags' names of the albums above a level. One without media is as open as can be: whoever took its
    last one out can put one in again."""
    return frozenset(name for name, own in album_levels(session).items() if own is not None and own > level)


def media_level(session: Session, tag_id: int) -> int | None:
    """What the album's level is without a chosen rating"""
    return session.scalar(select(_strictest_of_media(tag_id).c.level))


def _strictest_of_media(tag_id: int | None) -> Subquery:
    in_album, rated = item_tag.alias("in_album"), item_tag.alias("rated")
    rating = aliased(Tag, name="media_rating")
    wanted = in_album.c.tag_id.in_(select(Album.tag_id)) if tag_id is None else in_album.c.tag_id == tag_id
    return (
        select(in_album.c.tag_id, func.max(rating.level).label("level"))
        .join(MediaItem, MediaItem.id == in_album.c.item_id)
        .join(rated, rated.c.item_id == in_album.c.item_id)
        .join(rating, rating.id == rated.c.tag_id)
        .where(wanted, rating.level.is_not(None), NOT_DELETED)
        .group_by(in_album.c.tag_id)
        .subquery("strictest")
    )
