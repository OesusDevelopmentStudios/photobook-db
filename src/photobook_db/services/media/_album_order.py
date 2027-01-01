# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The media in albums and their places there. An album holds whole media, with all their variants. Nothing here
commits."""

from collections.abc import Collection
from datetime import datetime

from sqlalchemy import and_, bindparam, delete, func, insert, select, update
from sqlalchemy.orm import Session

from photobook_db.db.models import Album, MediaItem, album_media
from photobook_db.services.access import Restrictions
from photobook_db.services.albums import POSITION_STEP
from photobook_db.services.tags import ALBUM_NAMESPACE, TagName, stored_shared_name_id
from photobook_db.utils.problems import Problem, validation_error


def albums_of(session: Session, media_ids: Collection[int]) -> list[TagName]:
    """Those any of the media is in, by name"""
    in_one = select(album_media.c.album_id).where(album_media.c.media_id.in_(media_ids))
    names = session.scalars(select(Album.tag).where(Album.id.in_(in_one)).order_by(Album.tag))
    return [TagName(ALBUM_NAMESPACE, name) for name in names]


def add_to_albums(session: Session, links: list[tuple[int, TagName]]) -> None:
    """links: item id and album, of albums the items are not in. Their media go to the album's end, in the given order,
    each once."""
    if not links:
        return

    ids = {album: stored_shared_name_id(session, album) for album in dict.fromkeys(album for _item_id, album in links)}
    media_ids = _media_ids(session, [item_id for item_id, _album in links])
    for album, album_id in ids.items():
        new = dict.fromkeys(media_ids[item_id] for item_id, of_item in links if of_item == album)
        last = session.scalar(select(func.max(album_media.c.position)).where(album_media.c.album_id == album_id)) or 0
        session.execute(insert(album_media), [
            {"album_id": album_id, "media_id": media_id, "position": last + POSITION_STEP * number}
            for number, media_id in enumerate(new, start=1)
        ])


def take_album_places(session: Session, item_id: int, other_ids: list[int], new_tags: list[TagName]) -> None:
    """In each album the item's media was just added to: the first place one of the others has there. They keep theirs
    too, for when they come back."""
    links = album_media.c
    media_ids = _media_ids(session, [item_id, *other_ids])
    others = {media_ids[other] for other in other_ids}
    for album in new_tags:
        if album.namespace == ALBUM_NAMESPACE:
            album_id = stored_shared_name_id(session, album)
            place = select(func.min(links.position)).where(links.album_id == album_id, links.media_id.in_(others))
            session.execute(
                update(album_media)
                .where(links.album_id == album_id, links.media_id == media_ids[item_id])
                .values(position=session.scalar(place))
            )


def joined_places(session: Session, media_ids: Collection[int]) -> list[dict[str, int | datetime]]:
    """What set_places() needs for one media in the place of these: it is in each of their albums, at the first of
    their places there; when it was added is the latest time, so that the album did not change last before that."""
    links = album_media.c
    places = select(
        links.album_id, func.min(links.position).label("position"), func.max(links.added_at).label("added_at")
    )
    rows = session.execute(places.where(links.media_id.in_(media_ids)).group_by(links.album_id))
    return [dict(row) for row in rows.mappings()]


def set_places(session: Session, media_id: int, places: list[dict[str, int | datetime]]) -> None:
    """In the place of those it has"""
    session.execute(delete(album_media).where(album_media.c.media_id == media_id))
    if places:
        session.execute(insert(album_media), [{**place, "media_id": media_id} for place in places])


def place_behind(session: Session, media_id: int, other_id: int) -> None:
    """A media that is in no album goes to those of another one, right behind it. The albums did not change by that: it
    was added when the other was."""
    set_places(session, media_id, joined_places(session, [other_id]))
    albums = select(album_media.c.album_id).where(album_media.c.media_id == media_id)
    for album_id in session.scalars(albums).all():
        order = [one for one in _order(session, album_id) if one != media_id]
        following = order[order.index(other_id) + 1:]
        _place(session, album_id, [media_id], following[0] if following else None)


def move_in_album(
    session: Session, album_id: int, item_ids: list[int], before_item_id: int | None, restrictions: Restrictions
) -> None:
    """As MediaService.move_in_album() says, for ids given once each. Raises 404 not_found, or 422 validation_error for
    a place before a variant of one that moves."""
    named = [*item_ids, *([] if before_item_id is None else [before_item_id])]
    visible = select(MediaItem.id).where(MediaItem.id.in_(named), restrictions.visible_media_filter())
    is_seen = select(Album.id).where(Album.id == album_id, Album.tag.not_in(restrictions.hidden_albums))
    media_ids = _media_ids(session, session.scalars(visible).all())
    in_album = set() if session.scalar(is_seen) is None else set(_order(session, album_id))
    if len(media_ids) != len(named) or not in_album.issuperset(media_ids.values()):
        raise Problem(404, "not_found", "Not found", "A photo or video is not in this album.")

    moving = list(dict.fromkeys(media_ids[item_id] for item_id in item_ids))
    before = None if before_item_id is None else media_ids[before_item_id]
    if before in moving:
        raise validation_error("body.before_media_id", "Not one of the photos and videos that move, nor a variant")

    _place(session, album_id, moving, before)


def _media_ids(session: Session, item_ids: Collection[int]) -> dict[int, int]:
    """By item id"""
    return dict(session.execute(select(MediaItem.id, MediaItem.media_id).where(MediaItem.id.in_(item_ids))).all())


def _order(session: Session, album_id: int) -> dict[int, int]:
    """Media id to position, in the album's order"""
    links = album_media.c
    in_album = select(links.media_id, links.position).where(links.album_id == album_id)
    return dict(session.execute(in_album.order_by(links.position, links.media_id)).all())


def _place(session: Session, album_id: int, moving: list[int], before: int | None) -> None:
    """Puts these media of the album, in this order, just before that one, or at the end for None"""
    rest = [(media_id, position) for media_id, position in _order(session, album_id).items() if media_id not in moving]
    in_rest = [media_id for media_id, _position in rest]
    index = len(rest) if before is None else in_rest.index(before)
    new_positions = _positions_between(rest, index, len(moving))
    if new_positions is None:  # no room left in the gap: the whole album, numbered afresh
        in_order = [*in_rest[:index], *moving, *in_rest[index:]]
        placed = {media_id: POSITION_STEP * number for number, media_id in enumerate(in_order, start=1)}
    else:
        placed = dict(zip(moving, new_positions, strict=True))

    links = album_media.c
    is_link = and_(links.album_id == album_id, links.media_id == bindparam("link_media_id"))
    session.execute(
        update(album_media).where(is_link).values(position=bindparam("new_position")),
        [{"link_media_id": media_id, "new_position": position} for media_id, position in placed.items()],
    )


def _positions_between(order: list[tuple[int, int]], index: int, count: int) -> list[int] | None:
    """`count` positions in the gap before order[index] (after the last one if index is its length); None if the gap
    is too small."""
    low = order[index - 1][1] if index > 0 else 0
    if index == len(order):
        return [low + POSITION_STEP * number for number in range(1, count + 1)]

    high = order[index][1]
    step = (high - low) // (count + 1)
    if step < 1:
        return None

    return [low + step * number for number in range(1, count + 1)]
