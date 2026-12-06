# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Callable, Collection

from sqlalchemy import ColumnElement, and_, delete, not_, select

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, UserRestriction
from photobook_db.services.auth import Role, UserInfo
from photobook_db.services.search import (
    MAX_TERMS,
    TERM_MAX_LENGTH,
    TagMatch,
    matching_condition,
    parse_query,
    term_text,
    tag_matches,
)
from photobook_db.services.tags import TagName
from photobook_db.utils.problems import Problem


class Restrictions:
    """Parsed once per request. The only place that decides whether a user may see a media item or use a tag."""

    def __init__(self, blocked: list[TagMatch]) -> None:
        self._blocked = blocked

    @property
    def active(self) -> bool:
        return bool(self._blocked)

    def visible_media_filter(self) -> ColumnElement[bool]:
        """Added to every query that reads media: search, lookup by id, file, thumbnail, bulk changes. Deleted media
        are hidden from everyone, admins too."""
        return and_(NOT_DELETED, *(not_(matching_condition(match)) for match in self._blocked))

    def is_visible(self, tags: Collection[TagName]) -> bool:
        return not any(self.is_tag_hidden(tag) for tag in tags)

    def check_tags_allowed(self, tags_after: Collection[TagName]) -> None:
        """A media item with these tags must stay visible to the user. Raises 403 tag_restricted naming the blocked
        ones."""
        blocked = sorted(str(tag) for tag in tags_after if self.is_tag_hidden(tag))
        if blocked:
            raise Problem(
                403,
                "tag_restricted",
                "Tag not allowed",
                "An admin has restricted these tags for your account.",
                tags=blocked,
            )

    def is_tag_hidden(self, tag: TagName) -> bool:
        return any(tag_matches(match, tag) for match in self._blocked)


class AccessService:
    """A user's restricted tags: each a tag, or a pattern with '*' at the end for every tag it starts. A media item
    with any of them is hidden from the user."""

    def __init__(self, database: Database, namespace_names: Callable[[], Collection[str]]) -> None:
        self._database = database
        self._namespace_names = namespace_names

    def restricted_tags(self, user_id: int) -> list[str]:
        with self._database.session() as session:
            tags = select(UserRestriction.term).where(UserRestriction.user_id == user_id)
            return list(session.scalars(tags.order_by(UserRestriction.term)))

    def checked_restricted_tags(self, tags: list[str]) -> list[str]:
        """As namespace:name, sorted, without repeats. Raises 422 validation_error; call it before changing
        anything."""
        if len(tags) > MAX_TERMS:
            raise _invalid("body.restricted_tags", f"At most {MAX_TERMS} tags.")

        namespace_names = self._namespace_names()
        return sorted({
            _checked_tag(tag, f"body.restricted_tags.{index}", namespace_names) for index, tag in enumerate(tags)
        })

    def set_restricted_tags(self, user_id: int, tags: list[str]) -> list[str]:
        """Replaces the whole list. The tags need not exist yet. Raises 422 validation_error."""
        cleaned = self.checked_restricted_tags(tags)
        with self._database.session() as session:
            session.execute(delete(UserRestriction).where(UserRestriction.user_id == user_id))
            session.add_all(UserRestriction(user_id=user_id, term=tag) for tag in cleaned)
            session.commit()

        return cleaned

    def rewrite_restricted_tags(self, rewrite: Callable[[str], str | None]) -> None:
        """After a tag rename or delete: every user's tags go through `rewrite`; None removes a tag."""
        tags_by_user: dict[int, list[str]] = {}
        with self._database.session() as session:
            for restriction in session.scalars(select(UserRestriction)):
                tags_by_user.setdefault(restriction.user_id, []).append(restriction.term)

            for user_id, tags in tags_by_user.items():
                new_tags = sorted({new_tag for new_tag in map(rewrite, tags) if new_tag is not None})
                if new_tags != sorted(tags):
                    session.execute(delete(UserRestriction).where(UserRestriction.user_id == user_id))
                    session.add_all(UserRestriction(user_id=user_id, term=tag) for tag in new_tags)

            session.commit()

    def restrictions_for(self, user: UserInfo) -> Restrictions:
        """Read at each request, so a change applies at once. Admins are never restricted."""
        if user.role == Role.ADMIN:
            return Restrictions([])

        namespace_names = self._namespace_names()
        return Restrictions([_parsed(tag, namespace_names) for tag in self.restricted_tags(user.id)])


def _checked_tag(text: str, field: str, namespace_names: Collection[str]) -> str:
    try:
        return term_text(_parsed(text.strip(), namespace_names))
    except (Problem, ValueError):
        raise _invalid(field, "One tag, e.g. rating:private, or '*' at the end for many, e.g. character:*") from None


def _parsed(tag: str, namespace_names: Collection[str]) -> TagMatch:
    """Raises ValueError for anything but one tag or pattern, or Problem for one that does not parse."""
    if len(tag) > TERM_MAX_LENGTH:
        raise ValueError(tag)

    [match] = parse_query(tag, namespace_names).operands
    if not isinstance(match, TagMatch):
        raise ValueError(tag)

    return match


def _invalid(field: str, message: str) -> Problem:
    return Problem(
        422,
        "validation_error",
        "Invalid request",
        "The request body or parameters are invalid.",
        errors=[{"field": field, "message": message}],
    )
