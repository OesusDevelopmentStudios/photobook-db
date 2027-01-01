# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The search language for albums. A word without namespace is a general tag of the album, as for media; text in quotes
without one is a part of the album's name, and with a * after it how the name starts. author: and rating: are the
album's authors and its rating, as the user sees them."""

from collections.abc import Collection
from dataclasses import replace
from datetime import date

from photobook_db.services.albums import AlbumDetails
from photobook_db.services.search import All, DateMatch, Node, Not, QuotedMatch, TagMatch, parse_query, tag_matches
from photobook_db.services.tags import AUTHOR_NAMESPACE, GENERAL_NAMESPACE, RATING_NAMESPACE, TagName

_NO_NAMESPACE = ""  # none is called so


def parse_album_query(query: str, namespace_names: Collection[str]) -> All:
    """namespace_names: those of the albums' own tags. Raises 400 invalid_query."""
    prefixes = [*namespace_names, AUTHOR_NAMESPACE, RATING_NAMESPACE]
    return parse_query(query, prefixes, default_namespace=_NO_NAMESPACE)


def album_matches(
    node: Node, album: AlbumDetails, authors: Collection[str], first_day: date, last_day: date
) -> bool:
    """authors: also those of its media, if none are chosen. The days are those of its oldest and newest media."""
    if isinstance(node, TagMatch):
        return _has_tag(replace(node, namespace=node.namespace or GENERAL_NAMESPACE), album, authors)

    if isinstance(node, QuotedMatch):
        is_name = node.namespace == _NO_NAMESPACE
        return _is_called(node, album) if is_name else _has_tag(node.as_tag(), album, authors)

    if isinstance(node, DateMatch):
        return node.first <= last_day and first_day <= node.last

    if isinstance(node, Not):
        return not album_matches(node.operand, album, authors, first_day, last_day)

    matches = (album_matches(operand, album, authors, first_day, last_day) for operand in node.operands)
    return all(matches) if isinstance(node, All) else any(matches)


def _is_called(match: QuotedMatch, album: AlbumDetails) -> bool:
    name = album.name.casefold()
    return name.startswith(match.folded) if match.any_ending else match.folded in name


def _has_tag(match: TagMatch, album: AlbumDetails, authors: Collection[str]) -> bool:
    tags = [*album.tags, *(TagName(AUTHOR_NAMESPACE, author) for author in authors)]
    if album.rating is not None:
        tags.append(TagName(RATING_NAMESPACE, album.rating))

    return any(tag_matches(match, tag) for tag in tags)
