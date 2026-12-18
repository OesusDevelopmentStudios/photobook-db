# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Callable, Collection

from sqlalchemy import ColumnElement, and_, delete, not_, select

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, User, UserRestriction
from photobook_db.services.auth import Role, UserInfo
from photobook_db.services.search import (
    MAX_TERMS,
    AnyOf,
    TERM_MAX_LENGTH,
    TagMatch,
    matching_condition,
    parse_query,
    term_text,
    tag_matches,
)
from photobook_db.services.tags import TagName
from photobook_db.utils.problems import Problem, validation_error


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
        """A media item with these tags must stay visible to the user. Raises 422 invalid_tag, as for a malformed tag:
        the user is not told that a tag is restricted."""
        blocked = sorted(str(tag) for tag in tags_after if self.is_tag_hidden(tag))
        if blocked:
            raise Problem(422, "invalid_tag", "Invalid tag", "This tag cannot be given.", tag=blocked[0])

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

    def checked_restricted_tags(self, tags: list[str], field: str = "body.restricted_tags") -> list[str]:
        """As namespace:name, sorted, without repeats, for AuthService to save; the tags need not exist yet. Raises 422
        validation_error naming `field` and the place in it; call it before changing anything. Also for other lists
        written as restricted tags are."""
        if len(tags) > MAX_TERMS:
            raise validation_error(field, f"At most {MAX_TERMS} tags.")

        namespace_names = self._namespace_names()
        return sorted({_checked_tag(tag, f"{field}.{index}", namespace_names) for index, tag in enumerate(tags)})

    def matching(self, terms: list[str]) -> Restrictions:
        """Tags and patterns, matched as restricted tags are."""
        namespace_names = self._namespace_names()
        return Restrictions([_parsed(term, namespace_names) for term in terms])

    def rewritten_terms(self, terms: list[str], rewrite: Callable[[str], str | None]) -> list[str]:
        """After a tag rename or delete, as restricted tags are rewritten: None removes a term, and either of two
        (hero|villain, when namesakes of a renamed tag remain) becomes both. Sorted, without repeats."""
        namespace_names = self._namespace_names()
        rewritten = (new_term for new_term in map(rewrite, terms) if new_term is not None)
        return sorted({tag for term in rewritten for tag in _each_tag(term, namespace_names)})

    def rewrite_restricted_tags(self, rewrite: Callable[[str], str | None]) -> None:
        """After a tag rename or delete: every user's tags go through `rewrite`; None removes a tag, and either of two
        (hero|villain, when namesakes of a renamed tag remain) becomes both."""
        tags_by_user: dict[int, list[str]] = {}
        with self._database.session() as session:
            for restriction in session.scalars(select(UserRestriction)):
                tags_by_user.setdefault(restriction.user_id, []).append(restriction.term)

            for user_id, tags in tags_by_user.items():
                new_tags = self.rewritten_terms(tags, rewrite)
                if new_tags != sorted(tags):
                    session.execute(delete(UserRestriction).where(UserRestriction.user_id == user_id))
                    session.add_all(UserRestriction(user_id=user_id, term=tag) for tag in new_tags)

            session.commit()

    def restrictions_of_everyone(self) -> Restrictions:
        """Every restricted user's tags together: what the tagger may never take off an item, as that could show the
        item to one of them."""
        namespace_names = self._namespace_names()
        with self._database.session() as session:
            terms = select(UserRestriction.term).join(User, User.id == UserRestriction.user_id)
            rows = session.scalars(terms.where(User.role != Role.ADMIN).distinct())
            return Restrictions([_parsed(term, namespace_names) for term in rows])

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
        message = "One tag, e.g. rating:private, or '*' at the end for many, e.g. character:*"
        raise validation_error(field, message) from None


def _each_tag(term: str, namespace_names: Collection[str]) -> list[str]:
    [tree] = parse_query(term, namespace_names).operands
    return [term_text(operand) for operand in tree.operands] if isinstance(tree, AnyOf) else [term]


def _parsed(tag: str, namespace_names: Collection[str]) -> TagMatch:
    """Raises ValueError for anything but one tag or pattern, or Problem for one that does not parse."""
    if len(tag) > TERM_MAX_LENGTH:
        raise ValueError(tag)

    [match] = parse_query(tag, namespace_names).operands
    if not isinstance(match, TagMatch):
        raise ValueError(tag)

    return match
