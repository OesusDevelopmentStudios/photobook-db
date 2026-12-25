# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Callable, Collection, Iterable
from functools import cached_property

from sqlalchemy import ColumnElement, and_, delete, not_, select, true, update

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, Tag, User, UserRestriction
from photobook_db.services.albums import stricter_albums
from photobook_db.services.auth import Role, UserInfo, UserLimits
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
from photobook_db.services.tags import ALBUM_NAMESPACE, RATING_NAMESPACE, TagName, stored_copyright_owners
from photobook_db.utils.problems import Problem, validation_error


class Restrictions:
    """Parsed once per request. The only place that decides whether a user may see a media item or an album, or use a
    tag. Media with a blocked tag are hidden. A hidden album is not there, but its media are, if nothing blocks them."""

    def __init__(
        self,
        blocked: list[TagMatch],
        find_hidden_albums: Callable[[], frozenset[str]] = frozenset,
        find_copyright_owners: Callable[[], dict[str, str]] = dict,
    ) -> None:
        self._blocked = blocked
        self._find_hidden_albums = find_hidden_albums
        self._find_copyright_owners = find_copyright_owners

    @property
    def active(self) -> bool:
        return bool(self._blocked)

    def visible_media_filter(self) -> ColumnElement[bool]:
        """Added to every query that reads media: search, lookup by id, file, thumbnail, bulk changes. Deleted media
        are hidden from everyone, admins too."""
        return and_(NOT_DELETED, self.allowed_media_filter())

    def allowed_media_filter(self) -> ColumnElement[bool]:
        """What the user may see, deleted media too: only to look past a deletion, never to show anything."""
        return and_(true(), *(not_(matching_condition(match)) for match in self._blocked))

    @cached_property
    def hidden_albums(self) -> frozenset[str]:
        """Their tags' names. Looked up when first needed: most requests, e.g. for a thumbnail, do not."""
        return self._find_hidden_albums()

    @cached_property
    def copyright_owners(self) -> dict[str, str]:
        """Each copyright tag that has an owner, with its owner: a term naming the owner names their tags too. Looked
        up when first needed."""
        return self._find_copyright_owners()

    def is_visible(self, tags: Collection[TagName]) -> bool:
        return not any(self._is_blocked(tag) for tag in tags)

    def visible_tags(self, tags: Iterable[TagName]) -> list[TagName]:
        """Of a media item the user sees: without its hidden albums"""
        return [tag for tag in tags if not self.is_tag_hidden(tag)]

    def check_tags_given(self, tags: Iterable[TagName]) -> None:
        """By the user, to media: not those of hidden albums. Raises as check_tags_allowed()."""
        self._refuse(tag for tag in tags if self._is_hidden_album(tag))

    def check_tags_allowed(self, tags_after: Collection[TagName]) -> None:
        """A media item with these tags must stay visible to the user. Raises 422 invalid_tag, as for a malformed tag:
        the user is not told that a tag is restricted."""
        self._refuse(tag for tag in tags_after if self._is_blocked(tag))

    def is_tag_hidden(self, tag: TagName) -> bool:
        return self._is_blocked(tag) or self._is_hidden_album(tag)

    def _is_blocked(self, tag: TagName) -> bool:
        owners = self.copyright_owners if tag.owner is not None and self._names_owners else None
        return any(tag_matches(match, tag, owners) for match in self._blocked)

    @cached_property
    def _names_owners(self) -> bool:
        return any(match.owner is not None for match in self._blocked)

    def _is_hidden_album(self, tag: TagName) -> bool:
        return tag.namespace == ALBUM_NAMESPACE and tag.name in self.hidden_albums

    @staticmethod
    def _refuse(tags: Iterable[TagName]) -> None:
        refused = sorted(str(tag) for tag in tags)
        if refused:
            raise Problem(422, "invalid_tag", "Invalid tag", "This tag cannot be given.", tag=refused[0])


class AccessService:
    """What each user may see: up to a highest rating, and nothing with one of their restricted tags, each a tag or a
    pattern with '*' at the end for every tag it starts. Other media do not exist for the user, nor do albums above the
    highest rating."""

    def __init__(self, database: Database, namespace_names: Callable[[], Collection[str]]) -> None:
        self._database = database
        self._namespace_names = namespace_names

    def limits(self, user_id: int) -> UserLimits:
        with self._database.session() as session:
            tags = select(UserRestriction.term).where(UserRestriction.user_id == user_id)
            max_rating = select(Tag.name).join(User, User.max_rating_id == Tag.id).where(User.id == user_id)
            return UserLimits(
                tuple(session.scalars(tags.order_by(UserRestriction.term))), session.scalar(max_rating)
            )

    def checked_limits(self, restricted_tags: list[str], max_rating: str | None) -> UserLimits:
        """For AuthService to save; the tags need not exist yet, the rating must. Raises 422 validation_error naming
        the field, and the place in the list; call it before changing anything."""
        field = "body.restricted_tags"
        tags = self.checked_terms(restricted_tags, field)
        for index, tag in enumerate(restricted_tags):
            if tag.strip().lower().startswith(f"{RATING_NAMESPACE}:"):
                raise validation_error(f"{field}.{index}", "Ratings are limited by the highest rating.")

        with self._database.session() as session:
            ratings = session.scalars(select(Tag.name).where(Tag.level.is_not(None)).order_by(Tag.level)).all()

        if max_rating is not None and max_rating not in ratings:
            raise validation_error("body.max_rating", f"One of: {', '.join(ratings)}")

        return UserLimits(tuple(tags), max_rating)

    def checked_terms(self, tags: list[str], field: str) -> list[str]:
        """Lists written as restricted tags are: as namespace:name, sorted, without repeats. Raises 422
        validation_error naming `field` and the place in it."""
        if len(tags) > MAX_TERMS:
            raise validation_error(field, f"At most {MAX_TERMS} tags.")

        namespace_names = self._namespace_names()
        return sorted({_checked_tag(tag, f"{field}.{index}", namespace_names) for index, tag in enumerate(tags)})

    def matching(self, terms: list[str]) -> Restrictions:
        """Tags and patterns, matched as restricted tags are."""
        namespace_names = self._namespace_names()
        blocked = [_parsed(term, namespace_names) for term in terms]
        return Restrictions(blocked, find_copyright_owners=self._copyright_owners)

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

    def newly_visible_ratings(self, order: list[str]) -> dict[str, list[str]]:
        """What each user would see that they do not see now, by username, if the ratings had this order, the most open
        first; without the users it changes nothing for or shows less."""
        with self._database.session() as session:
            levels = dict(session.execute(select(Tag.name, Tag.level).where(Tag.level.is_not(None))).all())
            limited = select(User.username, Tag.name).join(Tag, Tag.id == User.max_rating_id)
            limits = session.execute(limited.where(User.role != Role.ADMIN).order_by(User.username)).all()

        newly_visible = {
            username: [name for name in order[:order.index(limit) + 1] if levels[name] > levels[limit]]
            for username, limit in limits
        }
        return {username: names for username, names in newly_visible.items() if names}

    def follow_rating_merge(self, old: TagName, new: TagName) -> None:
        """Before the items of a rating go to another: users limited to it keep seeing nothing they did not. Merged into
        a stricter one, its items are out of their sight, so their limit is the next more open rating; else it is the
        new one. Raises 409 rating_in_use if there is no more open one, and then changes nothing."""
        with self._database.session() as session:
            rows = session.execute(select(Tag.name, Tag.id, Tag.level).where(Tag.level.is_not(None))).all()
            ratings = {name: (rating_id, level) for name, rating_id, level in rows}
            old_id, old_level = ratings[old.name]
            limited = select(User.username).where(User.max_rating_id == old_id).order_by(User.username)
            usernames = session.scalars(limited).all()
            if not usernames:
                return

            limit_id, new_level = ratings[new.name]
            if new_level > old_level:
                more_open = [(level, rating_id) for rating_id, level in ratings.values() if level < old_level]
                if not more_open:
                    raise Problem(
                        409,
                        "rating_in_use",
                        "The rating is a limit",
                        f"{', '.join(usernames)} may see nothing stricter. Give them another highest rating first.",
                    )

                _level, limit_id = max(more_open)

            session.execute(update(User).where(User.max_rating_id == old_id).values(max_rating_id=limit_id))
            session.commit()

    def restrictions_of_everyone(self) -> Restrictions:
        """Every restricted user's tags together: what the tagger may never take off an item, as that could show the
        item to one of them. Not their ratings, which the tagger never touches."""
        namespace_names = self._namespace_names()
        with self._database.session() as session:
            terms = select(UserRestriction.term).join(User, User.id == UserRestriction.user_id)
            rows = session.scalars(terms.where(User.role != Role.ADMIN).distinct())
            blocked = [_parsed(term, namespace_names) for term in rows]
            return Restrictions(blocked, find_copyright_owners=self._copyright_owners)

    def restrictions_for(self, user: UserInfo) -> Restrictions:
        """Read at each request, so a change applies at once. Admins are never restricted."""
        if user.role == Role.ADMIN:
            return Restrictions([])

        namespace_names = self._namespace_names()
        blocked = [_parsed(tag, namespace_names) for tag in self.limits(user.id).restricted_tags]
        with self._database.session() as session:
            limit = session.scalar(
                select(Tag.level).join(User, User.max_rating_id == Tag.id).where(User.id == user.id)
            )
            if limit is None:
                return Restrictions(blocked, find_copyright_owners=self._copyright_owners)

            stricter = session.scalars(select(Tag.name).where(Tag.level > limit))
            blocked += [TagMatch(RATING_NAMESPACE, name) for name in stricter]

        return Restrictions(blocked, lambda: self._stricter_albums(limit), self._copyright_owners)

    def _copyright_owners(self) -> dict[str, str]:
        with self._database.session() as session:
            return stored_copyright_owners(session)

    def _stricter_albums(self, level: int) -> frozenset[str]:
        with self._database.session() as session:
            return stricter_albums(session, level)


def _checked_tag(text: str, field: str, namespace_names: Collection[str]) -> str:
    try:
        return term_text(_parsed(text.strip(), namespace_names))
    except (Problem, ValueError):
        message = "One tag, e.g. general:draft, or '*' at the end for many, e.g. character:*"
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
