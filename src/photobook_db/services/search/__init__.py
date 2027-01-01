# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from photobook_db.services.search._parser import (
    All,
    AnyOf,
    DateMatch,
    Node,
    Not,
    QuotedMatch,
    TagMatch,
    parse_query,
)
from photobook_db.services.search._conditions import matching_condition
from photobook_db.services.search._meta_terms import is_search_only
from photobook_db.services.search._rewrite import (
    TermRewrite,
    owner_left_in_term,
    owner_renamed_in_term,
    renamed_in_term,
    replaced_in_term,
    term_text,
    without_namespace_in_term,
    without_tag_in_term,
)
from photobook_db.services.search._terms import MAX_TERMS, TERM_MAX_LENGTH, tag_matches
from photobook_db.services.search._service import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    REFUSED_NAMESPACES,
    MediaKind,
    Order,
    SearchPage,
    SearchRequest,
    SearchService,
    Sort,
)

__all__ = [
    "All",
    "AnyOf",
    "DEFAULT_LIMIT",
    "DateMatch",
    "MAX_LIMIT",
    "MAX_TERMS",
    "MediaKind",
    "Node",
    "Not",
    "Order",
    "QuotedMatch",
    "REFUSED_NAMESPACES",
    "SearchPage",
    "SearchRequest",
    "SearchService",
    "Sort",
    "TERM_MAX_LENGTH",
    "TagMatch",
    "TermRewrite",
    "is_search_only",
    "matching_condition",
    "parse_query",
    "owner_left_in_term",
    "owner_renamed_in_term",
    "renamed_in_term",
    "replaced_in_term",
    "tag_matches",
    "term_text",
    "without_namespace_in_term",
    "without_tag_in_term",
]
