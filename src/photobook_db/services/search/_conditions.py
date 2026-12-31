# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection
from datetime import datetime, time, timedelta

from sqlalchemy import ColumnElement, and_, false, not_, or_, select, true

from photobook_db.db.models import Category, Media, MediaItem, Namespace, Tag, item_tag, media_tag
from photobook_db.services.search._parser import All, DateMatch, Node, Not, TagMatch
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    AUTHOR_NAMESPACE,
    CATEGORY_NAMESPACE,
    name_starts_with,
    owned_through,
    tag_id_query,
)


def matching_condition(node: Node, hidden_albums: Collection[str] = ()) -> ColumnElement[bool]:
    """hidden_albums: tags no media have, for a user the albums do not exist for."""
    if isinstance(node, TagMatch):
        return _has_tag(node, hidden_albums)

    if isinstance(node, DateMatch):
        return _taken_within(node)

    if isinstance(node, Not):
        return not_(matching_condition(node.operand, hidden_albums))

    if isinstance(node, All):
        return and_(true(), *(matching_condition(operand, hidden_albums) for operand in node.operands))

    return or_(*(matching_condition(operand, hidden_albums) for operand in node.operands))


def _has_tag(match: TagMatch, hidden_albums: Collection[str]) -> ColumnElement[bool]:
    """Finds the matching tags first, then their media: both steps use an index."""
    if match.namespace == CATEGORY_NAMESPACE:
        return _in_category(match)

    matching_tags = tag_id_query(Namespace.name == match.namespace)
    if match.any_name_starting:
        if match.name:
            matching_tags = matching_tags.where(name_starts_with(match.name))
    else:
        matching_tags = matching_tags.where(Tag.name == match.name)

    if match.namespace == ALBUM_NAMESPACE and hidden_albums:
        matching_tags = matching_tags.where(Tag.name.not_in(hidden_albums))

    if match.owner is not None:
        matching_tags = matching_tags.where(owned_through(match.owner))

    if match.namespace == AUTHOR_NAMESPACE:
        return MediaItem.media_id.in_(select(media_tag.c.media_id).where(media_tag.c.tag_id.in_(matching_tags)))

    media_with_tag = select(item_tag.c.item_id).where(item_tag.c.tag_id.in_(matching_tags))
    return MediaItem.id.in_(media_with_tag)


def _in_category(match: TagMatch) -> ColumnElement[bool]:
    if match.owner is not None:
        return false()

    is_named = name_starts_with(match.name, Category.name) if match.any_name_starting else Category.name == match.name
    categories = select(Category.id).where(is_named)
    return MediaItem.media_id.in_(select(Media.id).where(Media.category_id.in_(categories)))


def _taken_within(match: DateMatch) -> ColumnElement[bool]:
    start = datetime.combine(match.first, time.min)
    end = datetime.combine(match.last + timedelta(days=1), time.min)
    return and_(MediaItem.taken_at >= start, MediaItem.taken_at < end)
