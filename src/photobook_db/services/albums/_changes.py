# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What an album goes through with its tag, in the transaction that changes the tag. A deleted tag takes its album along
(ON DELETE CASCADE)."""

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from photobook_db.db.models import Album, AlbumNamespace, AlbumTag, Tag, album_tag_link
from photobook_db.services.albums._ratings import album_level
from photobook_db.services.tags import default_album_name


def follow_renamed_tag(session: Session, old_tag_id: int, new_tag_id: int) -> None:
    """The album goes to the new tag, in place of the one made with it. A name nobody chose follows the tag."""
    session.execute(delete(Album).where(Album.tag_id == new_tag_id))
    album = session.scalars(select(Album).where(Album.tag_id == old_tag_id)).one()
    names = dict(session.execute(select(Tag.id, Tag.name).where(Tag.id.in_([old_tag_id, new_tag_id]))).all())
    if album.name == default_album_name(names[old_tag_id]):
        album.name = default_album_name(names[new_tag_id])

    album.tag_id = new_tag_id
    session.flush()


def merge_into(session: Session, old_tag_id: int, new_tag_id: int) -> None:
    """The new tag's album keeps its name and its values of one-tag namespaces, and gets the other's further tags; also
    the other's chosen rating, if that is stricter than its own. The media are in the new album already."""
    _keep_stricter_rating(session, old_tag_id, new_tag_id)
    both = select(Album.tag_id, Album.id).where(Album.tag_id.in_([old_tag_id, new_tag_id]))
    albums = dict(session.execute(both).all())
    old_id, new_id = albums[old_tag_id], albums[new_tag_id]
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


def _keep_stricter_rating(session: Session, old_tag_id: int, new_tag_id: int) -> None:
    old, new = (
        session.scalars(select(Album).where(Album.tag_id == tag_id)).one() for tag_id in (old_tag_id, new_tag_id)
    )
    chosen_level = session.scalar(select(Tag.level).where(Tag.id == old.rating_id))
    own_level = album_level(session, new_tag_id)
    if chosen_level is not None and (own_level is None or chosen_level > own_level):
        new.rating_id = old.rating_id
        session.flush()
