# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album is as strict as its strictest photo or video, unless a rating was chosen for it."""

from sqlalchemy import ColumnElement, Select, Subquery, func, select
from sqlalchemy.orm import Session, aliased

from photobook_db.db.models import NOT_DELETED, Album, Media, Tag, media_tag

_Chosen = aliased(Tag, name="chosen_rating")


def stricter_albums(session: Session, level: int) -> frozenset[str]:
    """The album: tags' names of the albums above a level. One without media is as open as can be: whoever took its
    last one out can put one in again."""
    query, album_level = _with_levels(select(Tag.name).join(Album, Album.tag_id == Tag.id))
    return frozenset(session.scalars(query.where(album_level > level)))


def album_level(session: Session, tag_id: int) -> int | None:
    """None for an album without media or a chosen rating."""
    query, level = _with_levels(select(Album.id))
    return session.scalar(query.where(Album.tag_id == tag_id).with_only_columns(level))


def _with_levels(query: Select) -> tuple[Select, ColumnElement[int]]:
    """For a query of Album, with the level of each"""
    strictest = _strictest_of_media()
    query = query.outerjoin(_Chosen, _Chosen.id == Album.rating_id)
    query = query.outerjoin(strictest, strictest.c.tag_id == Album.tag_id)
    return query, func.coalesce(_Chosen.level, strictest.c.level)


def _strictest_of_media() -> Subquery:
    in_album, rated = media_tag.alias("in_album"), media_tag.alias("rated")
    rating = aliased(Tag, name="media_rating")
    return (
        select(in_album.c.tag_id, func.max(rating.level).label("level"))
        .join(Media, Media.id == in_album.c.media_id)
        .join(rated, rated.c.media_id == in_album.c.media_id)
        .join(rating, rating.id == rated.c.tag_id)
        .where(in_album.c.tag_id.in_(select(Album.tag_id)), rating.level.is_not(None), NOT_DELETED)
        .group_by(in_album.c.tag_id)
        .subquery("strictest")
    )
