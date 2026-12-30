# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import bindparam, func, select, update
from sqlalchemy.orm import Session

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.utils.problems import Problem, validation_error


@dataclass(frozen=True)
class _Member:
    media_id: int
    is_allowed: bool  # by the user's restrictions
    is_deleted: bool

    @property
    def is_visible(self) -> bool:
        return self.is_allowed and not self.is_deleted


class VariantsService:
    """Media linked as variants of each other: one group in one order, the same for everyone. Its first is shown for the
    group; whoever may not see that one gets the first they may see, and is never told of the others. Each variant keeps
    its own tags. Deleted ones keep their place, for when they come back."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def variants_of(self, media_id: int, restrictions: Restrictions) -> list[int]:
        """Those the user sees, this one included, in their order; empty if the user sees no other. Raises 404
        not_found."""
        with self._database.session() as session:
            return _visible_variants(_group_of(session, media_id, restrictions))

    def visible_counts(self, groups: Collection[int], restrictions: Restrictions) -> dict[int, int]:
        """How many variants the user sees of each of these groups; without groups of which they see fewer than two."""
        if not groups:
            return {}

        counts = (
            select(MediaItem.variant_group, func.count())
            .where(MediaItem.variant_group.in_(groups), restrictions.visible_media_filter())
            .group_by(MediaItem.variant_group)
            .having(func.count() > 1)
        )
        with self._database.session() as session:
            return dict(session.execute(counts).all())

    def link(self, media_ids: list[int], restrictions: Restrictions) -> list[int]:
        """The groups they are in become one, with all their members; the first of media_ids then is the first variant
        the user sees. Gives them as variants_of() does. All or nothing: raises 404 not_found, without saying which id,
        for one the user cannot see, and 422 validation_error for fewer than two."""
        unique_ids = list(dict.fromkeys(media_ids))
        if len(unique_ids) < 2:
            raise validation_error("body.media_ids", "At least two photos or videos")

        with self._database.session() as session:
            _lock(session)
            groups: list[list[_Member]] = []
            grouped: set[int] = set()
            for media_id in unique_ids:
                if media_id not in grouped:
                    group = _group_of(session, media_id, restrictions)
                    groups.append(group)
                    grouped.update(member.media_id for member in group)

            linked = _save_with_first(session, groups, unique_ids[0])
            session.commit()

        return _visible_variants(linked)

    def take_places(self, media_id: int, other_ids: list[int], groups: list[list[int]]) -> None:
        """For the admin, once an item stands for others that are deleted: it joins their variants, and is the first
        if one of them was. groups: variants_of() each of them and the item, from before."""
        everything = Restrictions([])
        left = [one for group in groups for one in group if one != media_id and one not in other_ids]
        if left:
            first = next(group[0] for group in groups if group)
            self.link([media_id if first in other_ids else first, media_id, *left], everything)

    def put_first(self, media_id: int, restrictions: Restrictions) -> list[int]:
        """Ahead of all variants the user sees. Gives them as variants_of() does; nothing changes if there is no other.
        Raises 404 not_found."""
        with self._database.session() as session:
            _lock(session)
            group = _group_of(session, media_id, restrictions)
            if _visible_variants(group):
                group = _save_with_first(session, [group], media_id)
                session.commit()

        return _visible_variants(group)

    def unlink(self, media_id: int, restrictions: Restrictions) -> None:
        """Takes it out of its group; the others stay linked. Nothing changes if the user sees no other variant, as they
        do not know of the group. Raises 404 not_found."""
        with self._database.session() as session:
            _lock(session)
            if _visible_variants(_group_of(session, media_id, restrictions)):
                alone = update(MediaItem).where(MediaItem.id == media_id)
                session.execute(alone.values(variant_group=None, variant_rank=None))
                session.commit()


def _lock(session: Session) -> None:
    """The write lock, before anything is read: no one else changes a group between the look and the change."""
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def _group_of(session: Session, media_id: int, restrictions: Restrictions) -> list[_Member]:
    """In its order, with those the user cannot see; only the item itself if it is in no group. Raises 404 not_found."""
    visible = select(MediaItem.variant_group).where(MediaItem.id == media_id, restrictions.visible_media_filter())
    found = session.execute(visible).one_or_none()
    if found is None:
        raise Problem(404, "not_found", "Not found", "A photo or video does not exist.")

    group = found.variant_group
    in_group = MediaItem.id == media_id if group is None else MediaItem.variant_group == group
    members = select(MediaItem.id, restrictions.allowed_media_filter(), ~NOT_DELETED).where(in_group)
    rows = session.execute(members.order_by(MediaItem.variant_rank))
    return [_Member(member_id, bool(is_allowed), bool(is_deleted)) for member_id, is_allowed, is_deleted in rows]


def _visible_variants(group: list[_Member]) -> list[int]:
    visible_ids = [member.media_id for member in group if member.is_visible]
    return visible_ids if len(visible_ids) > 1 else []


def _save_with_first(session: Session, groups: list[list[_Member]], first_id: int) -> list[_Member]:
    """One group of them all, one after the other, but with this one ahead of all the user sees. What a group had ahead
    of these and the user may not see stays ahead: else they would replace it for others without knowing. A deleted
    one does not, as the choice is newer."""
    unseen = [member for group in groups for member in _ahead_unseen(group)]
    others = [member for group in groups for member in group if member not in unseen]
    first = next(member for member in others if member.media_id == first_id)
    in_order = [*unseen, first, *(member for member in others if member is not first)]

    new_group = (session.scalar(select(func.max(MediaItem.variant_group))) or 0) + 1
    table = MediaItem.__table__
    session.execute(
        update(table)
        .where(table.c.id == bindparam("member_id"))
        .values(variant_group=new_group, variant_rank=bindparam("new_rank")),
        [{"member_id": member.media_id, "new_rank": rank} for rank, member in enumerate(in_order)],
    )
    return in_order


def _ahead_unseen(group: list[_Member]) -> list[_Member]:
    first_visible = next(index for index, member in enumerate(group) if member.is_visible)
    return [member for member in group[:first_visible] if not member.is_allowed]
