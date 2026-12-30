# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import Row, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, MediaItem, NotDuplicate
from photobook_db.services.auto_tagging import Fingerprints
from photobook_db.utils.time import utc_now

_LOOKED_UP_AT_ONCE = 10_000  # files in one IN (...), as SQLite takes 32,766 values in a statement


@dataclass(frozen=True)
class DuplicateSet:
    """Photos and videos that are nearly the same. Two of them may be alike only by way of a third."""

    media_ids: list[int]  # at least two, the one with the most pixels first
    likeness: float  # of the two most alike, up to 1


class DuplicatesService:
    """The pictures the tagger found to be nearly the same, as they are in the library now."""

    def __init__(self, database: Database, fingerprints: Fingerprints) -> None:
        self._database = database
        self._fingerprints = fingerprints

    def list_sets(self) -> list[DuplicateSet]:
        """The most alike first. Without deleted media, and without pairs that are linked as variants or were said to be
        different. Each item is in one set at most."""
        pairs = self._fingerprints.duplicates()
        media = self._existing({sha256 for pair in pairs for sha256 in (pair.first, pair.second)})
        different = self._different()
        set_of: dict[str, set[str]] = {}
        likeness: dict[str, float] = {}  # by file: of the first pair it is in, the most alike
        for pair in pairs:
            first, second = media.get(pair.first), media.get(pair.second)
            if first is None or second is None or _are_variants(first, second):
                continue
            if _in_order(first.id, second.id) in different:
                continue

            for sha256 in (pair.first, pair.second):
                set_of.setdefault(sha256, {sha256})
                likeness.setdefault(sha256, pair.likeness)

            smaller, larger = sorted((set_of[pair.first], set_of[pair.second]), key=len)
            if smaller is not larger:
                larger |= smaller
                set_of.update(dict.fromkeys(smaller, larger))

        sets = {id(files): files for files in set_of.values()}.values()
        found = [
            DuplicateSet(
                [one.id for one in sorted((media[sha256] for sha256 in files), key=_largest_first)],
                max(likeness[sha256] for sha256 in files),
            )
            for files in sets
        ]
        return sorted(found, key=lambda one: (-one.likeness, one.media_ids))

    def mark_different(self, media_id: int, others: Collection[int]) -> None:
        """It is no duplicate of any of these, all existing: not listed with them again."""
        now = utc_now()
        pairs = [_in_order(media_id, other) for other in others]
        rows = [{"first_id": first, "second_id": second, "created_at": now} for first, second in pairs]
        with self._database.session() as session:
            session.execute(insert(NotDuplicate).on_conflict_do_nothing(), rows)
            session.commit()

    def undo_different(self, media_id: int) -> bool:
        """Takes back what was last said of this one with mark_different(). Gives whether there was any."""
        of_it = or_(NotDuplicate.first_id == media_id, NotDuplicate.second_id == media_id)
        last = select(func.max(NotDuplicate.created_at)).where(of_it).scalar_subquery()
        with self._database.session() as session:
            undone = session.execute(
                delete(NotDuplicate).where(of_it, NotDuplicate.created_at == last),
                execution_options={"synchronize_session": False},
            ).rowcount
            session.commit()

        return undone > 0

    def _different(self) -> set[tuple[int, int]]:
        with self._database.session() as session:
            rows = session.execute(select(NotDuplicate.first_id, NotDuplicate.second_id))
            return {(first_id, second_id) for first_id, second_id in rows}

    def _existing(self, files: set[str]) -> dict[str, Row]:
        """By SHA-256"""
        columns = select(
            MediaItem.id, MediaItem.sha256, MediaItem.width, MediaItem.height, MediaItem.file_size,
            MediaItem.variant_group,
        )
        wanted = sorted(files)
        with self._database.session() as session:
            return {
                row.sha256: row
                for start in range(0, len(wanted), _LOOKED_UP_AT_ONCE)
                for row in session.execute(
                    columns.where(MediaItem.sha256.in_(wanted[start:start + _LOOKED_UP_AT_ONCE]), NOT_DELETED)
                )
            }


def _are_variants(first: Row, second: Row) -> bool:
    return first.variant_group is not None and first.variant_group == second.variant_group


def _in_order(first_id: int, second_id: int) -> tuple[int, int]:
    """As the pairs are stored"""
    return min(first_id, second_id), max(first_id, second_id)


def _largest_first(media: Row) -> tuple[int, int, int]:
    return -media.width * media.height, -media.file_size, media.id
