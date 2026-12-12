# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from photobook_db.services.search._parser import (
    All,
    AnyOf,
    DateMatch,
    Node,
    Not,
    TagMatch,
    parse_query,
)
from photobook_db.services.search._conditions import matching_condition
from photobook_db.services.search._hidden_filters import FilteredQuery, apply_hidden_filters
from photobook_db.services.search._rewrite import (
    renamed_in_term,
    replaced_in_term,
    term_text,
    without_namespace_in_term,
    without_tag_in_term,
)
from photobook_db.services.search._terms import MAX_TERMS, TERM_MAX_LENGTH, checked_terms, tag_matches
from photobook_db.services.search._service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    AlbumSummary,
    MediaKind,
    Order,
    SearchCount,
    SearchPage,
    SearchRequest,
    SearchService,
    Sort,
)

__all__ = [
    "AlbumSummary",
    "All",
    "AnyOf",
    "DEFAULT_LIMIT",
    "DateMatch",
    "FilteredQuery",
    "MAX_LIMIT",
    "MAX_TERMS",
    "MediaKind",
    "Node",
    "Not",
    "Order",
    "SearchCount",
    "SearchPage",
    "SearchRequest",
    "SearchService",
    "Sort",
    "TERM_MAX_LENGTH",
    "TagMatch",
    "apply_hidden_filters",
    "checked_terms",
    "matching_condition",
    "parse_query",
    "renamed_in_term",
    "replaced_in_term",
    "tag_matches",
    "term_text",
    "without_namespace_in_term",
    "without_tag_in_term",
]
