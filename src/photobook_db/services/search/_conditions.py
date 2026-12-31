# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection
from datetime import datetime, time, timedelta

from sqlalchemy import ColumnElement, and_, false, func, not_, or_, select, true

from photobook_db.db.models import Album, MediaItem, Namespace, Tag, item_tag
from photobook_db.services.search._parser import All, DateMatch, Node, Not, QuotedMatch, TagMatch
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    SHARED_NAMES,
    media_with_names,
    name_starts_with,
    owned_through,
    tag_id_query,
)


def matching_condition(node: Node, hidden_albums: Collection[str] = ()) -> ColumnElement[bool]:
    """hidden_albums: tags no media have, for a user the albums do not exist for."""
    if isinstance(node, TagMatch):
        return _has_tag(node, hidden_albums)

    if isinstance(node, QuotedMatch):
        is_album = node.namespace == ALBUM_NAMESPACE
        return _in_album_called(node, hidden_albums) if is_album else _has_tag(node.as_tag(), hidden_albums)

    if isinstance(node, DateMatch):
        return _taken_within(node)

    if isinstance(node, Not):
        return not_(matching_condition(node.operand, hidden_albums))

    if isinstance(node, All):
        return and_(true(), *(matching_condition(operand, hidden_albums) for operand in node.operands))

    return or_(*(matching_condition(operand, hidden_albums) for operand in node.operands))


def _has_tag(match: TagMatch, hidden_albums: Collection[str]) -> ColumnElement[bool]:
    """Finds the matching tags first, then their media: both steps use an index."""
    if match.namespace in SHARED_NAMES:
        return _has_shared_name(match, hidden_albums)

    matching_tags = tag_id_query(Namespace.name == match.namespace)
    if match.any_name_starting:
        if match.name:
            matching_tags = matching_tags.where(name_starts_with(match.name))
    else:
        matching_tags = matching_tags.where(Tag.name == match.name)

    if match.owner is not None:
        matching_tags = matching_tags.where(owned_through(match.owner))

    media_with_tag = select(item_tag.c.item_id).where(item_tag.c.tag_id.in_(matching_tags))
    return MediaItem.id.in_(media_with_tag)


def _has_shared_name(match: TagMatch, hidden_albums: Collection[str]) -> ColumnElement[bool]:
    """An author, a category or an album"""
    if match.owner is not None:
        return false()

    name = SHARED_NAMES[match.namespace]
    conditions = [name_starts_with(match.name, name) if match.any_name_starting else name == match.name]
    if match.namespace == ALBUM_NAMESPACE and hidden_albums:
        conditions.append(name.not_in(hidden_albums))

    return MediaItem.media_id.in_(media_with_names(match.namespace, *conditions))


def _in_album_called(match: QuotedMatch, hidden_albums: Collection[str]) -> ColumnElement[bool]:
    """Albums may share a name: in any of them"""
    name = func.casefold(Album.name)  # registered on every database connection
    is_called = name_starts_with(match.folded, name) if match.any_ending else name == match.folded
    return MediaItem.media_id.in_(media_with_names(ALBUM_NAMESPACE, is_called, Album.tag.not_in(hidden_albums)))


def _taken_within(match: DateMatch) -> ColumnElement[bool]:
    start = datetime.combine(match.first, time.min)
    end = datetime.combine(match.last + timedelta(days=1), time.min)
    return and_(MediaItem.taken_at >= start, MediaItem.taken_at < end)
