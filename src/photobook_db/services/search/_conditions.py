# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Mapping
from datetime import datetime, time, timedelta

from sqlalchemy import ColumnElement, and_, false, not_, or_, select, true

from photobook_db.db.models import MediaItem, Namespace, Tag, item_tag
from photobook_db.services.search._parser import All, DateMatch, Node, Not, QuotedMatch, TagMatch
from photobook_db.services.search._terms import tag_matches
from photobook_db.services.tags import (
    META_NAMESPACE,
    SHARED_NAMES,
    TagName,
    media_with_names,
    name_starts_with,
    owned_through,
    tag_id_query,
)


def matching_condition(
    node: Node, meta_terms: Mapping[str, ColumnElement[bool]] | None = None
) -> ColumnElement[bool]:
    """meta_terms: what more there is under meta: than the tags media have, by name."""
    if isinstance(node, TagMatch):
        return _has_tag(node, meta_terms or {})

    if isinstance(node, QuotedMatch):
        return _has_tag(node.as_tag(), meta_terms or {})

    if isinstance(node, DateMatch):
        return _taken_within(node)

    if isinstance(node, Not):
        return not_(matching_condition(node.operand, meta_terms))

    if isinstance(node, All):
        return and_(true(), *(matching_condition(operand, meta_terms) for operand in node.operands))

    return or_(*(matching_condition(operand, meta_terms) for operand in node.operands))


def _has_tag(match: TagMatch, meta_terms: Mapping[str, ColumnElement[bool]]) -> ColumnElement[bool]:
    """Finds the matching tags first, then their media: both steps use an index."""
    if match.namespace in SHARED_NAMES:
        return _has_shared_name(match)

    matching_tags = tag_id_query(Namespace.name == match.namespace)
    if match.any_name_starting:
        if match.name:
            matching_tags = matching_tags.where(name_starts_with(match.name))
    else:
        matching_tags = matching_tags.where(Tag.name == match.name)

    if match.owner is not None:
        matching_tags = matching_tags.where(owned_through(match.owner))

    media_with_tag = select(item_tag.c.item_id).where(item_tag.c.tag_id.in_(matching_tags))
    matching_terms = [
        condition for name, condition in meta_terms.items() if tag_matches(match, TagName(META_NAMESPACE, name))
    ]
    return or_(MediaItem.id.in_(media_with_tag), *matching_terms)


def _has_shared_name(match: TagMatch) -> ColumnElement[bool]:
    """An author or a category"""
    if match.owner is not None:
        return false()

    name = SHARED_NAMES[match.namespace]
    is_named = name_starts_with(match.name, name) if match.any_name_starting else name == match.name
    return MediaItem.media_id.in_(media_with_names(match.namespace, is_named))


def _taken_within(match: DateMatch) -> ColumnElement[bool]:
    start = datetime.combine(match.first, time.min)
    end = datetime.combine(match.last + timedelta(days=1), time.min)
    return and_(MediaItem.taken_at >= start, MediaItem.taken_at < end)
