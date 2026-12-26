# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The places of media in their albums. Nothing here commits."""

from sqlalchemy import and_, bindparam, func, select, update
from sqlalchemy.orm import Session

from photobook_db.db.models import Media, Namespace, Tag, media_tag
from photobook_db.services.access import Restrictions
from photobook_db.services.tags import ALBUM_NAMESPACE, TagName, normalized_tag_name, stored_tag_id, tag_id_query
from photobook_db.utils.problems import Problem

# The gap between neighbours in an album: most moves change one row, and the album is renumbered when a gap runs out.
POSITION_STEP = 1024


def album_order(session: Session, tag_id: int) -> dict[int, int]:
    """Media id to position, in the album's order; empty for a tag that is no album."""
    links = media_tag.c
    rows = session.execute(
        select(links.media_id, links.position)
        .where(links.tag_id == tag_id, links.position.is_not(None))
        .order_by(links.position, links.media_id)
    ).all()
    return dict(rows)


def new_links(session: Session, links: list[tuple[int, int]]) -> list[dict[str, object]]:
    """Rows for media_tag from (media id, tag id): in an album, each new one goes to the end, in the given order."""
    tag_ids = {tag_id for _media_id, tag_id in links}
    album_tag_ids = set(session.scalars(tag_id_query(Tag.id.in_(tag_ids), Namespace.name == ALBUM_NAMESPACE)))
    last_positions = dict(
        session.execute(
            select(media_tag.c.tag_id, func.max(media_tag.c.position))
            .where(media_tag.c.tag_id.in_(album_tag_ids))
            .group_by(media_tag.c.tag_id)
        ).all()
    )
    rows: list[dict[str, object]] = []
    for media_id, tag_id in links:
        position = None
        if tag_id in album_tag_ids:
            position = (last_positions.get(tag_id) or 0) + POSITION_STEP
            last_positions[tag_id] = position

        rows.append({"media_id": media_id, "tag_id": tag_id, "position": position})

    return rows


def place_in_album(session: Session, tag_id: int, media_ids: list[int], kept: dict[int, int] | None) -> None:
    """The album tag's links of media_ids get positions: the kept ones, else after its other media, in the order
    given. Nothing for a tag that is no album."""
    if not media_ids or not _is_album(session, tag_id):
        return

    links = media_tag.c
    if kept is not None:
        positions = [kept[media_id] for media_id in media_ids]
    else:
        last = session.scalar(
            select(func.max(links.position)).where(links.tag_id == tag_id, links.media_id.not_in(media_ids))
        )
        positions = [(last or 0) + POSITION_STEP * number for number in range(1, len(media_ids) + 1)]

    is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == bindparam("link_tag_id"))
    session.execute(
        update(media_tag).where(is_link).values(position=bindparam("new_position")),
        [
            {"link_media_id": media_id, "link_tag_id": tag_id, "new_position": position}
            for media_id, position in zip(media_ids, positions, strict=True)
        ],
    )


def take_album_places(session: Session, media_id: int, other_ids: list[int], new_tags: list[TagName]) -> None:
    """In each album the item was just added to: the first place one of the others has there. They keep theirs too, for
    when they come back."""
    albums = [tag for tag in new_tags if tag.namespace == ALBUM_NAMESPACE]
    links = media_tag.c
    for tag_id in [stored_tag_id(session, album) for album in albums]:
        place = select(func.min(links.position)).where(links.tag_id == tag_id, links.media_id.in_(other_ids))
        session.execute(
            update(media_tag)
            .where(links.tag_id == tag_id, links.media_id == media_id)
            .values(position=session.scalar(place))
        )


def _is_album(session: Session, tag_id: int) -> bool:
    return session.scalar(tag_id_query(Tag.id == tag_id, Namespace.name == ALBUM_NAMESPACE)) is not None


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


def move_in_album(
    session: Session, album: str, media_ids: list[int], before_media_id: int | None, restrictions: Restrictions
) -> None:
    """As MediaService.move_in_album() says, for ids given once each. Raises 404 not_found."""
    links = media_tag.c
    album_tag = session.scalar(
        tag_id_query(Namespace.name == ALBUM_NAMESPACE, Tag.name == normalized_tag_name(album))
    )
    order = session.execute(
        select(links.media_id, links.position)
        .where(links.tag_id == album_tag)
        .order_by(links.position, links.media_id)
    ).all()
    named = set(media_ids) | ({before_media_id} if before_media_id is not None else set())
    visible = set(
        session.scalars(select(Media.id).where(Media.id.in_(named), restrictions.visible_media_filter()))
    )
    if album_tag is None or not named <= {media_id for media_id, _position in order} or not named <= visible:
        raise Problem(404, "not_found", "Not found", "A photo or video is not in this album.")

    moving = set(media_ids)
    rest = [(media_id, position) for media_id, position in order if media_id not in moving]
    index = len(rest) if before_media_id is None else [media_id for media_id, _ in rest].index(before_media_id)
    new_positions = _positions_between(rest, index, len(media_ids))
    if new_positions is None:  # no room left in the gap: the whole album, numbered afresh
        before, after = [media_id for media_id, _ in rest[:index]], [media_id for media_id, _ in rest[index:]]
        in_order = before + media_ids + after
        placed = {media_id: POSITION_STEP * number for number, media_id in enumerate(in_order, start=1)}
    else:
        placed = dict(zip(media_ids, new_positions, strict=True))

    is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == album_tag)
    session.execute(
        update(media_tag).where(is_link).values(position=bindparam("new_position")),
        [{"link_media_id": media_id, "new_position": position} for media_id, position in placed.items()],
    )
