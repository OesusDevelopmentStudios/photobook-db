# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The search language for albums. A word without namespace is a general tag of the album, as for media; text in quotes
without one is a part of the album's name, and with a * after it how the name starts. rating: is the album's rating, as
the album list gives it."""

from collections.abc import Collection
from dataclasses import replace
from datetime import date

from photobook_db.services.albums import AlbumDetails
from photobook_db.services.search import All, DateMatch, Node, Not, QuotedMatch, TagMatch, parse_query, tag_matches
from photobook_db.services.tags import GENERAL_NAMESPACE, RATING_NAMESPACE, TagName

_NO_NAMESPACE = ""  # none is called so


def parse_album_query(query: str, namespace_names: Collection[str]) -> All:
    """The albums' own namespaces, and rating. Raises 400 invalid_query."""
    return parse_query(query, [*namespace_names, RATING_NAMESPACE], default_namespace=_NO_NAMESPACE)


def album_matches(node: Node, album: AlbumDetails, first_day: date, last_day: date) -> bool:
    """The days are those of its oldest and newest media."""
    if isinstance(node, TagMatch):
        return _has_tag(replace(node, namespace=node.namespace or GENERAL_NAMESPACE), album)

    if isinstance(node, QuotedMatch):
        return _is_called(node, album) if node.namespace == _NO_NAMESPACE else _has_tag(node.as_tag(), album)

    if isinstance(node, DateMatch):
        return node.first <= last_day and first_day <= node.last

    if isinstance(node, Not):
        return not album_matches(node.operand, album, first_day, last_day)

    matches = (album_matches(operand, album, first_day, last_day) for operand in node.operands)
    return all(matches) if isinstance(node, All) else any(matches)


def _is_called(match: QuotedMatch, album: AlbumDetails) -> bool:
    name = album.name.casefold()
    return name.startswith(match.folded) if match.any_ending else match.folded in name


def _has_tag(match: TagMatch, album: AlbumDetails) -> bool:
    rating = () if album.rating is None else (TagName(RATING_NAMESPACE, album.rating),)
    return any(tag_matches(match, tag) for tag in (*album.tags, *rating))
