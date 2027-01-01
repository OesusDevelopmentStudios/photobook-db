# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What tells albums of the same name apart."""

from collections.abc import Collection
from dataclasses import dataclass


@dataclass(frozen=True)
class AlbumLabel:
    """What may stand beside an album's name"""

    authors: tuple[str, ...] = ()
    year: int | None = None  # that of its oldest media
    category: str | None = None


def needed_label(own: AlbumLabel, others: Collection[AlbumLabel]) -> AlbumLabel:
    """others: of the other albums with the same name. Nothing if there are none, else the authors, then the year, then
    the category: each only while another album has all before it in common."""
    if not others:
        return AlbumLabel()

    others = [other for other in others if other.authors == own.authors]
    if not others:
        return AlbumLabel(own.authors)

    if all(other.year != own.year for other in others):
        return AlbumLabel(own.authors, own.year)

    return own
