# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The search language for albums. A word, or a text in quotes, without namespace is a general tag, or a part of the
album's name or tag; rating: is the album's rating, as the album list gives it."""

from collections.abc import Collection
from datetime import date

from photobook_db.services.albums import AlbumDetails
from photobook_db.services.search import All, DateMatch, Node, Not, QuotedMatch, TagMatch, parse_query, tag_matches
from photobook_db.services.tags import GENERAL_NAMESPACE, RATING_NAMESPACE, TagName

_ANY_TEXT = ""  # no namespace has this name


def parse_album_query(query: str, namespace_names: Collection[str]) -> All:
    """The albums' own namespaces, and rating. Raises 400 invalid_query."""
    return parse_query(query, [*namespace_names, RATING_NAMESPACE], default_namespace=_ANY_TEXT)


def album_matches(node: Node, album: AlbumDetails, first_day: date, last_day: date) -> bool:
    """The days are those of its oldest and newest media."""
    if isinstance(node, TagMatch):
        return _has_text(node, album) if node.namespace == _ANY_TEXT else _has_tag(node, album)

    if isinstance(node, QuotedMatch):
        if node.namespace != _ANY_TEXT:
            return _has_tag(node.as_tag(), album)

        return node.folded in album.name.casefold() or _has_text(node.as_tag(), album)

    if isinstance(node, DateMatch):
        return node.first <= last_day and first_day <= node.last

    if isinstance(node, Not):
        return not album_matches(node.operand, album, first_day, last_day)

    matches = (album_matches(operand, album, first_day, last_day) for operand in node.operands)
    return all(matches) if isinstance(node, All) else any(matches)


def _has_text(match: TagMatch, album: AlbumDetails) -> bool:
    if match.owner is not None:  # album tags have none
        return False

    if match.name in album.name.lower() or match.name in album.tag:
        return True

    return _has_tag(TagMatch(GENERAL_NAMESPACE, match.name, match.any_name_starting), album)


def _has_tag(match: TagMatch, album: AlbumDetails) -> bool:
    rating = () if album.rating is None else (TagName(RATING_NAMESPACE, album.rating),)
    return any(tag_matches(match, tag) for tag in (*album.tags, *rating))
