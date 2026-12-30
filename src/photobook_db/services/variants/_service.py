# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection
from dataclasses import dataclass, replace

from sqlalchemy import bindparam, delete, func, select, update
from sqlalchemy.orm import Session

from photobook_db.db import Database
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
            _lock(session)
            media: dict[int, list[_Member]] = {}
            for item_id in unique_ids:
                variants = _all_variants(session, item_id, restrictions)
                media.setdefault(variants[0].media_id, variants)

            linked = _save_with_first(session, list(media.values()), unique_ids[0])
            session.commit()

        return _visible_variants(linked)

    def take_places(self, item_id: int, other_ids: list[int], groups: list[list[int]]) -> None:
        """For the admin, once an item stands for others that are deleted: it joins their variants, and is the first
        if one of them was. groups: variants_of() each of them and the item, from before."""
        everything = Restrictions([])
        left = [one for group in groups for one in group if one != item_id and one not in other_ids]
        if left:
            first = next(group[0] for group in groups if group)
            self.link([item_id if first in other_ids else first, item_id, *left], everything)

    def put_first(self, item_id: int, restrictions: Restrictions) -> list[int]:
        """Ahead of all variants the user sees. Gives them as variants_of() does; nothing changes if there is no other.
        Raises 404 not_found."""
        with self._database.session() as session:
            _lock(session)
            variants = _all_variants(session, item_id, restrictions)
            if _visible_variants(variants):
                variants = _save_with_first(session, [variants], item_id)
                session.commit()

        return _visible_variants(variants)

    def unlink(self, item_id: int, restrictions: Restrictions) -> None:
        """It becomes a media of its own; the others stay linked. Nothing changes if the user sees no other variant, as
        they do not know of any. Raises 404 not_found."""
        with self._database.session() as session:
            _lock(session)
            if _visible_variants(_all_variants(session, item_id, restrictions)):
                own_media = Media()
                session.add(own_media)
                session.flush()
                session.execute(
                    update(MediaItem).where(MediaItem.id == item_id).values(media_id=own_media.id, rank=0)
                )
                session.commit()


def _lock(session: Session) -> None:
    """The write lock, before anything is read: no one else links or unlinks between the look and the change."""
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def _all_variants(session: Session, item_id: int, restrictions: Restrictions) -> list[_Member]:
    """Of the item's media, itself included, in their order, with those the user cannot see. Raises 404 not_found if
    they cannot see the item."""
    visible = select(MediaItem.media_id).where(MediaItem.id == item_id, restrictions.visible_media_filter())
    media_id = session.scalar(visible)
    if media_id is None:
        raise Problem(404, "not_found", "Not found", "A photo or video does not exist.")

    members = select(MediaItem.id, restrictions.allowed_media_filter(), ~NOT_DELETED)
    rows = session.execute(members.where(MediaItem.media_id == media_id).order_by(MediaItem.rank))
    return [
        _Member(member_id, media_id, bool(is_allowed), bool(is_deleted)) for member_id, is_allowed, is_deleted in rows
    ]


def _visible_variants(variants: list[_Member]) -> list[int]:
    visible_ids = [member.item_id for member in variants if member.is_visible]
    return visible_ids if len(visible_ids) > 1 else []


def _save_with_first(session: Session, media: list[list[_Member]], first_id: int) -> list[_Member]:
    """All their variants in one media, one after the other, but with this one ahead of all the user sees. What a media
    had ahead of these and the user may not see stays ahead: else they would replace it for others without knowing. A
    deleted one does not, as the choice is newer."""
    unseen = [member for variants in media for member in _ahead_unseen(variants)]
    others = [member for variants in media for member in variants if member not in unseen]
    first = next(member for member in others if member.item_id == first_id)
    in_order = [*unseen, first, *(member for member in others if member is not first)]

    table = MediaItem.__table__
    session.execute(
        update(table)
        .where(table.c.id == bindparam("member_id"))
        .values(media_id=first.media_id, rank=bindparam("new_rank")),
        [{"member_id": member.item_id, "new_rank": rank} for rank, member in enumerate(in_order)],
    )
    emptied = {member.media_id for member in in_order} - {first.media_id}
    session.execute(delete(Media).where(Media.id.in_(emptied)))
    return [replace(member, media_id=first.media_id) for member in in_order]


def _ahead_unseen(variants: list[_Member]) -> list[_Member]:
    first_visible = next(index for index, member in enumerate(variants) if member.is_visible)
    return [member for member in variants[:first_visible] if not member.is_allowed]
