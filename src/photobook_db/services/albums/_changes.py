# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What an album goes through when it is renamed, merged or emptied. Nothing here commits."""

from collections.abc import Collection

from sqlalchemy import delete, func, insert, literal, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from photobook_db.db.models import (
    Album, AlbumNamespace, AlbumTag, Tag, album_media, album_restriction, album_tag_link,
)
from photobook_db.services.albums._ratings import album_level
from photobook_db.services.tags import default_album_name

# The gap between neighbours in an album: most moves change one row, and the album is renumbered when a gap runs out.
POSITION_STEP = 1024


def rename_album(session: Session, album_id: int, new_tag: str) -> None:
    """A name nobody chose follows the tag."""
    album = session.get_one(Album, album_id)
    if album.name == default_album_name(album.tag):
        album.name = default_album_name(new_tag)

    album.tag = new_tag
    session.flush()


def merge_albums(session: Session, old_id: int, new_id: int) -> None:
    """The new album keeps its name, whether its authors are chosen and which, and its values of one-tag namespaces. It
    gets the other's further tags and its media, after its own; also the other's chosen rating, if that is stricter
    than its own then. Whoever is restricted from the other one is from this one too."""
    restricted = select(album_restriction.c.user_id, literal(new_id)).where(album_restriction.c.album_id == old_id)
    session.execute(
        sqlite_insert(album_restriction).from_select(["user_id", "album_id"], restricted).on_conflict_do_nothing()
    )
    _move_media(session, old_id, new_id)
    _keep_stricter_rating(session, old_id, new_id)
    links = album_tag_link.c
    kept = select(links.tag_id).where(links.album_id == new_id)
    namespace_of_kept = select(AlbumTag.namespace_id).where(AlbumTag.id.in_(kept))
    single_value = select(AlbumNamespace.id).where(AlbumNamespace.single_value)
    further = (
        select(links.tag_id)
        .join(AlbumTag, AlbumTag.id == links.tag_id)
        .where(
            links.album_id == old_id,
            links.tag_id.not_in(kept),
            AlbumTag.namespace_id.not_in(single_value) | AlbumTag.namespace_id.not_in(namespace_of_kept),
        )
    )
    tag_ids = session.scalars(further).all()
    if tag_ids:
        session.execute(insert(album_tag_link), [{"album_id": new_id, "tag_id": tag_id} for tag_id in tag_ids])


def delete_emptied_albums(session: Session, album_ids: Collection[int]) -> None:
    """Those of them without media, deleted ones included, as these may come back. One that a user is restricted from
    stays: else whoever makes it again would show it to them."""
    has_media = select(album_media.c.album_id).where(album_media.c.album_id == Album.id).exists()
    is_restricted = select(album_restriction.c.album_id).where(album_restriction.c.album_id == Album.id).exists()
    session.execute(delete(Album).where(Album.id.in_(album_ids), ~has_media, ~is_restricted))


def _move_media(session: Session, old_id: int, new_id: int) -> None:
    """In their order, with the time each was added; one that is in both albums keeps its place in the new one."""
    links = album_media.c
    last = select(func.coalesce(func.max(links.position), 0)).where(links.album_id == new_id)
    place = func.row_number().over(order_by=(links.position, links.media_id))
    moved = select(
        literal(new_id), links.media_id, session.scalar(last) + POSITION_STEP * place, links.added_at
    ).where(links.album_id == old_id)
    columns = ["album_id", "media_id", "position", "added_at"]
    session.execute(sqlite_insert(album_media).from_select(columns, moved).on_conflict_do_nothing())


def _keep_stricter_rating(session: Session, old_id: int, new_id: int) -> None:
    old, new = session.get_one(Album, old_id), session.get_one(Album, new_id)
    chosen_level = session.scalar(select(Tag.level).where(Tag.id == old.rating_id))
    own_level = album_level(session, new_id)
    if chosen_level is not None and (own_level is None or chosen_level > own_level):
        new.rating_id = old.rating_id
        session.flush()
