# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import bindparam, delete, func, select, update
from sqlalchemy.orm import Session

from photobook_db.db import Database, lock_for_writing
from photobook_db.db.models import NOT_DELETED, Media, MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.utils.problems import Problem, validation_error


@dataclass(frozen=True)
class _Member:
    item_id: int
    media_id: int
    is_allowed: bool  # by the user's restrictions
    is_deleted: bool

    @property
    def is_visible(self) -> bool:
        return self.is_allowed and not self.is_deleted


class VariantsService:
    """A media's items are variants of each other, in one order, the same for everyone. The first is shown for the
    media; whoever may not see that one gets the first they may see, and is never told of the others. Each variant keeps
    its own tags. Deleted ones keep their place, for when they come back."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def variants_of(self, item_id: int, restrictions: Restrictions) -> list[int]:
        """Those the user sees, this one included, in their order; empty if the user sees no other. Raises 404
        not_found."""
        with self._database.session() as session:
            return _visible_variants(_all_variants(session, item_id, restrictions))

    def visible_counts(self, media_ids: Collection[int], restrictions: Restrictions) -> dict[int, int]:
        """How many variants the user sees of each of these media; without media of which they see fewer than two."""
        counts = (
            select(MediaItem.media_id, func.count())
            .where(MediaItem.media_id.in_(media_ids), restrictions.visible_media_filter())
            .group_by(MediaItem.media_id)
            .having(func.count() > 1)
        )
        with self._database.session() as session:
            return dict(session.execute(counts).all())

    def link(self, item_ids: list[int], restrictions: Restrictions) -> list[int]:
        """The media they belong to become one, with all their variants; the first of item_ids then is the first the
        user sees. Gives them as variants_of() does. All or nothing: raises 404 not_found, without saying which id,
        for one the user cannot see, and 422 validation_error for fewer than two."""
        unique_ids = list(dict.fromkeys(item_ids))
        if len(unique_ids) < 2:
            raise validation_error("body.media_ids", "At least two photos or videos")

        with self._database.session() as session:
            lock_for_writing(session)
            linked = _link(session, unique_ids, restrictions)
            session.commit()

        return _visible_variants(linked)

    def set_order(self, media_id: int, item_ids: list[int], restrictions: Restrictions) -> None:
        """item_ids: all variants the user sees, in their new order. The others keep their places. Raises 404 not_found
        for a media the user sees nothing of, and 409 variants_changed if these are not the ones they see."""
        with self._database.session() as session:
            lock_for_writing(session)
            variants = _variants_in(session, media_id, restrictions)
            visible_ids = [member.item_id for member in variants if member.is_visible]
            if not visible_ids:
                raise _not_found()

            if sorted(item_ids) != sorted(visible_ids):
                detail = "Look at them again, then order them."
                raise Problem(409, "variants_changed", "The variants have changed", detail)

            _save(session, media_id, _in_new_order(variants, item_ids))
            session.commit()

    def put_first(self, item_id: int, restrictions: Restrictions) -> list[int]:
        """Ahead of all variants the user sees. Gives them as variants_of() does; nothing changes if there is no other.
        Raises 404 not_found."""
        with self._database.session() as session:
            lock_for_writing(session)
            variants = _all_variants(session, item_id, restrictions)
            visible_ids = _visible_variants(variants)
            if visible_ids:
                visible_ids.remove(item_id)
                visible_ids.insert(0, item_id)
                _save(session, variants[0].media_id, _in_new_order(variants, visible_ids))
                session.commit()

        return visible_ids

    def unlink(self, item_id: int, restrictions: Restrictions) -> None:
        """It becomes a media of its own; the others stay linked. Nothing changes if the user sees no other variant, as
        they do not know of any. Raises 404 not_found."""
        with self._database.session() as session:
            lock_for_writing(session)
            if _visible_variants(_all_variants(session, item_id, restrictions)):
                own_media = Media()
                session.add(own_media)
                session.flush()
                session.execute(
                    update(MediaItem).where(MediaItem.id == item_id).values(media_id=own_media.id, rank=0)
                )
                session.commit()


def take_places(session: Session, item_id: int, other_ids: Collection[int]) -> None:
    """For the admin, once an item stands for others, which were just deleted in this session: it joins the variants
    they had, and is the first if one of them was. Does not commit."""
    everything = Restrictions([])
    together = [item_id, *other_ids]
    media_ids = dict(session.execute(select(MediaItem.id, MediaItem.media_id).where(MediaItem.id.in_(together))).all())
    before = [
        [
            member.item_id for member in _variants_in(session, media_id, everything)
            if not member.is_deleted or member.item_id in other_ids
        ]
        for media_id in dict.fromkeys(media_ids[one] for one in together)
    ]
    with_variants = [variants for variants in before if len(variants) > 1]
    left = [one for variants in with_variants for one in variants if one != item_id and one not in other_ids]
    if left:
        first = with_variants[0][0]
        in_order = [item_id if first in other_ids else first, item_id, *left]
        _link(session, list(dict.fromkeys(in_order)), everything)


def _link(session: Session, item_ids: list[int], restrictions: Restrictions) -> list[_Member]:
    """As VariantsService.link() says, for ids given once each"""
    media: dict[int, list[_Member]] = {}
    for item_id in item_ids:
        variants = _all_variants(session, item_id, restrictions)
        media.setdefault(variants[0].media_id, variants)

    linked = _joined(list(media.values()), item_ids[0])
    _save(session, next(iter(media)), linked)
    return linked


def _all_variants(session: Session, item_id: int, restrictions: Restrictions) -> list[_Member]:
    """Of the item's media, itself included, in their order, with those the user cannot see. Raises 404 not_found if
    they cannot see the item."""
    visible = select(MediaItem.media_id).where(MediaItem.id == item_id, restrictions.visible_media_filter())
    media_id = session.scalar(visible)
    if media_id is None:
        raise _not_found()

    return _variants_in(session, media_id, restrictions)


def _variants_in(session: Session, media_id: int, restrictions: Restrictions) -> list[_Member]:
    """In their order, with those the user cannot see; none for a media that does not exist."""
    members = select(MediaItem.id, restrictions.allowed_media_filter(), ~NOT_DELETED)
    rows = session.execute(members.where(MediaItem.media_id == media_id).order_by(MediaItem.rank))
    return [
        _Member(member_id, media_id, bool(is_allowed), bool(is_deleted)) for member_id, is_allowed, is_deleted in rows
    ]


def _visible_variants(variants: list[_Member]) -> list[int]:
    visible_ids = [member.item_id for member in variants if member.is_visible]
    return visible_ids if len(visible_ids) > 1 else []


def _not_found() -> Problem:
    return Problem(404, "not_found", "Not found", "A photo or video does not exist.")


def _in_new_order(variants: list[_Member], visible_ids: list[int]) -> list[_Member]:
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


def _joined(media: list[list[_Member]], first_id: int) -> list[_Member]:
    """All their variants, one media after the other, but with this one ahead of all the user sees. What a media had
    ahead of these and the user may not see stays ahead: else they would replace it for others without knowing. A
    deleted one does not, as the choice is newer."""
    unseen = [member for variants in media for member in _ahead_unseen(variants)]
    others = [member for variants in media for member in variants if member not in unseen]
    first = next(member for member in others if member.item_id == first_id)
    return [*unseen, first, *(member for member in others if member is not first)]


def _save(session: Session, media_id: int, in_order: list[_Member]) -> None:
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


def _ahead_unseen(variants: list[_Member]) -> list[_Member]:
    first_visible = next(index for index, member in enumerate(variants) if member.is_visible)
    return [member for member in variants[:first_visible] if not member.is_allowed]
