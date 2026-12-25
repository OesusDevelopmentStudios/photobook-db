# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from dataclasses import dataclass

from sqlalchemy import Row, select

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, Media
from photobook_db.services.auto_tagging import Fingerprints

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
        """The most alike first. Without deleted media, and without pairs that are linked as variants. Each item is in
        one set at most."""
        pairs = self._fingerprints.duplicates()
        media = self._existing({sha256 for pair in pairs for sha256 in (pair.first, pair.second)})
        set_of: dict[str, set[str]] = {}
        likeness: dict[str, float] = {}  # by file: of the first pair it is in, the most alike
        for pair in pairs:
            first, second = media.get(pair.first), media.get(pair.second)
            if first is None or second is None or _are_variants(first, second):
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

    def _existing(self, files: set[str]) -> dict[str, Row]:
        """By SHA-256"""
        columns = select(Media.id, Media.sha256, Media.width, Media.height, Media.file_size, Media.variant_group)
        wanted = sorted(files)
        with self._database.session() as session:
            return {
                row.sha256: row
                for start in range(0, len(wanted), _LOOKED_UP_AT_ONCE)
                for row in session.execute(
                    columns.where(Media.sha256.in_(wanted[start:start + _LOOKED_UP_AT_ONCE]), NOT_DELETED)
                )
            }


def _are_variants(first: Row, second: Row) -> bool:
    return first.variant_group is not None and first.variant_group == second.variant_group


def _largest_first(media: Row) -> tuple[int, int, int]:
    return -media.width * media.height, -media.file_size, media.id
