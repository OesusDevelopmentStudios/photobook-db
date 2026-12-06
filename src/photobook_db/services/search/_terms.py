# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Collection

from photobook_db.services.search._parser import TagMatch, parse_query
from photobook_db.services.tags import TagName
from photobook_db.utils.problems import Problem

MAX_TERMS = 50
TERM_MAX_LENGTH = 200


def checked_terms(terms: list[str], field: str, namespace_names: Collection[str]) -> list[str]:
    """Raises 422 validation_error naming the term, e.g. body.hidden_filters.1."""
    cleaned = [term.strip() for term in terms]
    if len(cleaned) > MAX_TERMS:
        raise _invalid(field, f"At most {MAX_TERMS} terms.")

    for index, term in enumerate(cleaned):
        _check_term(term, f"{field}.{index}", namespace_names)

    return cleaned


def tag_matches(match: TagMatch, tag: TagName) -> bool:
    """The same meaning as the database condition built from the match, for a media item not stored yet."""
    if tag.namespace != match.namespace:
        return False

    return tag.name.startswith(match.name) if match.any_name_starting else tag.name == match.name


def _check_term(term: str, field: str, namespace_names: Collection[str]) -> None:
    has_space = any(character.isspace() for character in term)
    if not term or len(term) > TERM_MAX_LENGTH or has_space:
        raise _invalid(field, f"One search term: no spaces, 1 to {TERM_MAX_LENGTH} characters.")

    if term.startswith("-"):
        raise _invalid(field, "Write the term without a leading '-'.")

    try:
        parse_query(term, namespace_names)
    except Problem as problem:
        raise _invalid(field, f"{problem.detail} (at position {problem.extra.get('position')})") from None


def _invalid(field: str, message: str) -> Problem:
    return Problem(
        422,
        "validation_error",
        "Invalid request",
        "The request body or parameters are invalid.",
        errors=[{"field": field, "message": message}],
    )
