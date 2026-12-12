# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass

from photobook_db.db.models import NAMESPACE_NAME_MAX_LENGTH, TAG_NAME_MAX_LENGTH
from photobook_db.utils.problems import Problem, validation_error

GENERAL_NAMESPACE = "general"  # the namespace of a tag written without one: "summer" is "general:summer"
OWNER_SEPARATOR = "@"  # between a tag's name and its owner's: "hero@sample_studio"

# Search fields that use the namespace syntax (year:2025), so no namespace may have these names.
RESERVED_NAMESPACE_NAMES = frozenset({"year", "month", "date"})

# Tag names can become folder names: no path separators.
_PATH_CHARACTERS = {"/": "'/'", "\\": "'\\'"}
_SEARCH_OPERATORS = {",": "','", "|": "'|'", "(": "'('", ")": "')'", "*": "'*'"}

_NAMESPACE_NAME_PATTERN = re.compile(rf"[a-z0-9_]{{1,{NAMESPACE_NAME_MAX_LENGTH}}}")


@dataclass(frozen=True)
class TagName:
    namespace: str
    name: str
    owner: str | None = None  # the name of a copyright tag; the same name with another owner is another tag

    def __str__(self) -> str:
        return f"{self.namespace}:{self.name_with_owner()}"

    def name_with_owner(self) -> str:
        return self.name if self.owner is None else f"{self.name}{OWNER_SEPARATOR}{self.owner}"


def split_tag(text: str, namespace_names: Collection[str]) -> tuple[str, str]:
    """Splits only if the part before ':' is an existing namespace, so "re:zero" stays one general tag."""
    prefix, separator, rest = text.partition(":")
    namespace = prefix.strip().lower()
    if separator and namespace in namespace_names:
        return namespace, rest

    return GENERAL_NAMESPACE, text


def split_owner(text: str) -> tuple[str, str | None]:
    """"hero@sample_studio" → ("hero", "sample_studio"); without an owner, None. Not normalized."""
    name, separator, owner = text.partition(OWNER_SEPARATOR)
    return (name, owner) if separator else (text, None)


def normalized_name_prefix(typed_text: str) -> str:
    """Not checked against the rules: it is only compared with existing tags."""
    return re.sub(" +", "_", unicodedata.normalize("NFC", typed_text).lstrip().lower())


def normalized_tag_name(name: str) -> str:
    """Raises 422 invalid_tag."""
    return _normalized(name, "A tag name", name)


def normalized_owner_name(owner: str, tag_text: str) -> str:
    """The same rules as for a tag's name. Raises 422 invalid_tag naming the whole tag."""
    return _normalized(owner, "An owner's name", tag_text)


def _normalized(name: str, subject: str, tag_text: str) -> str:
    normalized = re.sub(" +", "_", unicodedata.normalize("NFC", name).strip().lower())
    problem = _tag_name_problem(normalized, subject)
    if problem is not None:
        raise Problem(422, "invalid_tag", "Invalid tag", problem, tag=tag_text)

    return normalized


def normalized_namespace_name(name: str) -> str:
    normalized = name.strip().lower()
    if not _NAMESPACE_NAME_PATTERN.fullmatch(normalized):
        raise validation_error("name", f"1 to {NAMESPACE_NAME_MAX_LENGTH} characters: letters a-z, digits and '_'")

    if normalized in RESERVED_NAMESPACE_NAMES:
        raise validation_error("name", f"'{normalized}' is a search field: year, month and date are reserved")

    return normalized


def _tag_name_problem(name: str, subject: str) -> str | None:
    if not name:
        return f"{subject} cannot be empty."

    if name in (".", ".."):
        return f"{subject} cannot be '.' or '..'."

    for character in name:
        if character in _PATH_CHARACTERS:
            return f"{subject} cannot contain {_PATH_CHARACTERS[character]}."

        if character in _SEARCH_OPERATORS:
            return f"{subject} cannot contain {_SEARCH_OPERATORS[character]}: it is a search operator."

        if character == OWNER_SEPARATOR:
            return f"{subject} cannot contain '{OWNER_SEPARATOR}': it separates a tag from its owner."

        if unicodedata.category(character) == "Cc":
            return f"{subject} cannot contain control characters."

    if name.startswith("-"):
        return f"{subject} cannot start with '-': it means NOT in a search."

    if len(name) > TAG_NAME_MAX_LENGTH:
        return f"{subject} can have at most {TAG_NAME_MAX_LENGTH} characters."

    return None
