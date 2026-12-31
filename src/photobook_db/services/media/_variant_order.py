# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The variants of media and their order. Nothing here commits, or changes tags."""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import bindparam, delete, select, update
from sqlalchemy.orm import Session

from photobook_db.db.models import NOT_DELETED, Media, MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.utils.problems import Problem


@dataclass(frozen=True)
class Member:
    item_id: int
    media_id: int
    is_allowed: bool  # by the user's restrictions
    is_deleted: bool

    @property
    def is_visible(self) -> bool:
        return self.is_allowed and not self.is_deleted


def order_after_merge(session: Session, item_id: int, other_ids: Collection[int]) -> list[Member]:
    """For the admin, once an item stands for others, which were just deleted in this session: it joins the variants
    they had, and is the first if one of them was. Empty if they had none that are left."""
    everything = Restrictions([])
    together = [item_id, *other_ids]
    media_ids = dict(session.execute(select(MediaItem.id, MediaItem.media_id).where(MediaItem.id.in_(together))).all())
    before = [
        [
            member.item_id for member in variants_in(session, media_id, everything)
            if not member.is_deleted or member.item_id in other_ids
        ]
        for media_id in dict.fromkeys(media_ids[one] for one in together)
    ]
    with_variants = [variants for variants in before if len(variants) > 1]
    left = [one for variants in with_variants for one in variants if one != item_id and one not in other_ids]
    if not left:
        return []

    first = with_variants[0][0]
    in_order = [item_id if first in other_ids else first, item_id, *left]
    return order_when_linked(session, list(dict.fromkeys(in_order)), everything)


def order_when_linked(session: Session, item_ids: list[int], restrictions: Restrictions) -> list[Member]:
    """All variants of their media as those of one, as VariantsService.link() says, for ids given once each"""
    media: dict[int, list[Member]] = {}
    for item_id in item_ids:
        variants = all_variants(session, item_id, restrictions)
        media.setdefault(variants[0].media_id, variants)

    return _joined(list(media.values()), item_ids[0])


def all_variants(session: Session, item_id: int, restrictions: Restrictions) -> list[Member]:
    """Of the item's media, itself included, in their order, with those the user cannot see. Raises 404 not_found if
    they cannot see the item."""
    visible = select(MediaItem.media_id).where(MediaItem.id == item_id, restrictions.visible_media_filter())
    media_id = session.scalar(visible)
    if media_id is None:
        raise not_found()

    return variants_in(session, media_id, restrictions)


def variants_in(session: Session, media_id: int, restrictions: Restrictions) -> list[Member]:
    """In their order, with those the user cannot see; none for a media that does not exist."""
    members = select(MediaItem.id, restrictions.allowed_media_filter(), ~NOT_DELETED)
    rows = session.execute(members.where(MediaItem.media_id == media_id).order_by(MediaItem.rank))
    return [
        Member(member_id, media_id, bool(is_allowed), bool(is_deleted)) for member_id, is_allowed, is_deleted in rows
    ]


def visible_variants(variants: list[Member]) -> list[int]:
    visible_ids = [member.item_id for member in variants if member.is_visible]
    return visible_ids if len(visible_ids) > 1 else []


def not_found() -> Problem:
    return Problem(404, "not_found", "Not found", "A photo or video does not exist.")


def in_new_order(variants: list[Member], visible_ids: list[int]) -> list[Member]:
    """The visible ones in this order, on the places they have among them. The others keep theirs; only deleted ones
    ahead of all go behind the first, as the choice of it is newer."""
    by_id = {member.item_id: member for member in variants}
    ordered = iter(visible_ids)
    in_order = [by_id[next(ordered)] if member.is_visible else member for member in variants]
    first = by_id[visible_ids[0]]
    place = in_order.index(first)
    unseen = [member for member in in_order[:place] if not member.is_allowed]
    deleted = [member for member in in_order[:place] if member.is_allowed]
    return [*unseen, first, *deleted, *in_order[place + 1:]]


def _joined(media: list[list[Member]], first_id: int) -> list[Member]:
    """All their variants, one media after the other, but with this one ahead of all the user sees. What a media had
    ahead of these and the user may not see stays ahead: else they would replace it for others without knowing. A
    deleted one does not, as the choice is newer."""
    unseen = [member for variants in media for member in _ahead_unseen(variants)]
    others = [member for variants in media for member in variants if member not in unseen]
    first = next(member for member in others if member.item_id == first_id)
    return [*unseen, first, *(member for member in others if member is not first)]


def save_order(session: Session, media_id: int, in_order: list[Member]) -> None:
    """These are the media's variants, in this order; the media they came from are gone."""
    table = MediaItem.__table__
    session.execute(
        update(table)
        .where(table.c.id == bindparam("member_id"))
        .values(media_id=media_id, rank=bindparam("new_rank")),
        [{"member_id": member.item_id, "new_rank": rank} for rank, member in enumerate(in_order)],
    )
    emptied = {member.media_id for member in in_order} - {media_id}
    session.execute(delete(Media).where(Media.id.in_(emptied)))


def _ahead_unseen(variants: list[Member]) -> list[Member]:
    first_visible = next(index for index, member in enumerate(variants) if member.is_visible)
    return [member for member in variants[:first_visible] if not member.is_allowed]
