# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Select,
    String,
    Subquery,
    and_,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    tuple_,
    union_all,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, Category, MediaItem, Namespace, Tag, TagImplication, item_tag
from photobook_db.services.tags._names import (
    TagName,
    normalized_name_prefix,
    normalized_namespace_name,
    normalized_owner_name,
    normalized_tag_name,
    split_owner,
    split_tag,
)
from photobook_db.services.tags._queries import (
    ALBUM_NAMESPACE,
    AUTHOR_NAMESPACE,
    CATEGORY_NAMESPACE,
    COPYRIGHT_NAMESPACE,
    SHARED_NAMESPACES,
    Owner,
    is_tag,
    name_starts_with,
    new_tag_id,
    owned_by,
    owner_id,
    owner_tag_id,
    stored_implications,
    stored_copyright_owners,
    stored_tag_id,
    tag_id_query,
    with_owner,
)
from photobook_db.services.tags._shared_names import (
    SHARED_NAMES,
    new_shared_name_id,
    shared_name_counts,
    shared_name_id,
    shared_name_usage,
)
from photobook_db.utils.cursor import decode_cursor, encode_cursor
from photobook_db.utils.problems import Problem, validation_error
from photobook_db.utils.time import utc_now


@dataclass(frozen=True)
class NamespaceInfo:
    name: str
    single_value: bool
    is_builtin: bool
    in_path_template: bool
    user_editable: bool = True  # false: the server alone sets its tags, e.g. "meta"
    allowed_values: tuple[str, ...] | None = None  # None: any name


@dataclass(frozen=True)
class TagPage:
    items: list["TagCount"]
    next_cursor: str | None  # None on the last page


@dataclass(frozen=True)
class TagCount:
    tag: TagName
    media_count: int


class TagSort(StrEnum):
    MOST_USED = "most_used"
    LEAST_USED = "least_used"
    NAME = "name"


META_NAMESPACE = "meta"
RATING_NAMESPACE = "rating"  # single-valued; every media item has one, and they have an order, the most open first
# Besides these, namespaces with fixed values (ratings) have no owners. A copyright tag has one at most, and only if it
# owns no other copyright tag: two levels, as sample_game@sample_studio.
_WITHOUT_OWNERS = (AUTHOR_NAMESPACE, ALBUM_NAMESPACE, META_NAMESPACE)
YEAR_TAG_PATTERN = "[0-9][0-9][0-9][0-9]"  # the name of a meta tag from year_tag(), as SQLite's GLOB finds it


def year_tag(taken_at: datetime) -> TagName:
    """The server gives it to every media item, also where only the file's date is known, as search and sorting do."""
    return TagName(META_NAMESPACE, f"{taken_at.year:04}")


# How many items have each tag, but not deleted ones. All its links, which SQLite counts in the index alone, less those
# of the few deleted items: looking up every linked item instead takes ten times as long.
_DELETED_LINKS = (
    select(item_tag.c.tag_id, func.count().label("media_count"))
    .where(item_tag.c.item_id.in_(select(MediaItem.id).where(MediaItem.deletion_id.is_not(None))))
    .group_by(item_tag.c.tag_id)
    .subquery("deleted_links")
)
_LINK_COUNT = select(func.count()).select_from(item_tag).where(item_tag.c.tag_id == Tag.id).correlate(Tag)
_MEDIA_COUNT = (_LINK_COUNT.scalar_subquery() - func.coalesce(_DELETED_LINKS.c.media_count, 0)).label("media_count")


class TagsService:
    def __init__(self, database: Database, path_template_namespaces: Callable[[], frozenset[str]]) -> None:
        self._database = database
        self._path_template_namespaces = path_template_namespaces

    def resolve_tags(self, texts: list[str], new_values_allowed: bool = False) -> list[TagName]:
        """In a single-value namespace a later tag replaces an earlier one. Fixed-value tags must exist unless
        `new_values_allowed`, so a typo cannot slip past a restriction such as rating:private."""
        tags = self._checked_copyright_owners(self.parse_tags(texts))
        self.check_user_editable(tags)
        if not new_values_allowed:
            self._check_fixed_values(tags, texts)

        single_value = self.single_value_namespace_names()
        kept: list[TagName] = []
        seen_single_value: set[str] = set()
        for tag in reversed(list(dict.fromkeys(tags))):
            if tag.namespace in single_value:
                if tag.namespace in seen_single_value:
                    continue

                seen_single_value.add(tag.namespace)

            kept.append(tag)

        return kept[::-1]

    def check_user_editable(self, tags: Collection[TagName]) -> None:
        """Raises 422 tag_read_only for tags of a namespace that only the server tags with: meta."""
        read_only = self.read_only_namespace_names()
        refused = [str(tag) for tag in tags if tag.namespace in read_only]
        if refused:
            raise Problem(
                422,
                "tag_read_only",
                "Tag set by the server",
                "The server sets these tags itself, from the file; they cannot be added or removed.",
                tags=refused,
            )

    def check_of_one_variant(self, texts: Iterable[str]) -> None:
        """Raises 422 invalid_tag for an author, a category or an album, which a media's variants have together."""
        shared = next((tag for tag in self.parse_tags(texts) if tag.namespace in SHARED_NAMESPACES), None)
        if shared is not None:
            detail = "Authors, the category and albums belong to the whole photo or video, not to its tags."
            raise Problem(422, "invalid_tag", "Not a tag", detail, tag=str(shared))

    def fixed_values(self) -> dict[str, list[str]]:
        """Ratings the most open first, other values in the order they were added."""
        query = (
            select(Namespace.name, Tag.name)
            .join(Tag, Tag.namespace_id == Namespace.id)
            .where(Namespace.fixed_values.is_(True))
            .order_by(Tag.level, Tag.id)
        )
        values: dict[str, list[str]] = {}
        with self._database.session() as session:
            for name in session.scalars(select(Namespace.name).where(Namespace.fixed_values.is_(True))):
                values[name] = []

            for namespace_name, tag_name in session.execute(query):
                values[namespace_name].append(tag_name)

            values[CATEGORY_NAMESPACE] = list(session.scalars(select(Category.name).order_by(Category.id)))

        return values

    def ratings(self) -> list[TagName]:
        """The most open first"""
        return [TagName(RATING_NAMESPACE, name) for name in self.fixed_values()[RATING_NAMESPACE]]

    def order_ratings(self, names: list[str]) -> None:
        """All of them, the most open first. Raises 409 ratings_changed if they are not the ratings there are."""
        if sorted(names) != sorted(rating.name for rating in self.ratings()):
            raise Problem(409, "ratings_changed", "The ratings have changed", "Look at them again, then order them.")

        with self._database.session() as session:
            for level, name in enumerate(names):
                session.execute(update(Tag).where(Tag.level.is_not(None), Tag.name == name).values(level=level))

            session.commit()

    def parse_tag(self, text: str) -> TagName:
        """"Author:Sample Artist" → author:sample_artist; "hero@Sample Studio" → general:hero@sample_studio.
        Raises 422 invalid_tag, also for an owner in a namespace whose tags have none."""
        [tag] = self.parse_tags([text])
        return tag

    def parse_tags(self, texts: Iterable[str]) -> list[TagName]:
        """Each as parse_tag() does, with the namespaces read once for all."""
        namespace_names = self.namespace_names()
        with_owners = self.namespaces_with_owners()
        return [_parsed_tag(text, namespace_names, with_owners) for text in texts]

    def namespaces_with_owners(self) -> set[str]:
        query = select(Namespace.name).where(Namespace.fixed_values.is_(False), Namespace.name.not_in(_WITHOUT_OWNERS))
        with self._database.session() as session:
            return set(session.scalars(query))

    def tag_exists(self, tag: TagName) -> bool:
        with self._database.session() as session:
            if tag.namespace in SHARED_NAMESPACES:
                return shared_name_id(session, tag) is not None

            return session.scalar(tag_id_query(is_tag(tag))) is not None

    def implications(self) -> dict[TagName, list[TagName]]:
        """As stored_implications() says."""
        with self._database.session() as session:
            return stored_implications(session)

    def add_implication(self, tag: TagName, implied: TagName) -> None:
        """Stored as given, either tag created if new; the tag admin checks it first and applies it."""
        with self._database.session() as session:
            ids = {"tag_id": stored_tag_id(session, tag), "implied_tag_id": stored_tag_id(session, implied)}
            session.merge(TagImplication(**ids, created_at=utc_now()))
            session.commit()

    def remove_implication(self, tag: TagName, implied: TagName) -> bool:
        """False if there was no such implication."""
        query = delete(TagImplication).where(
            TagImplication.tag_id == tag_id_query(is_tag(tag)).scalar_subquery(),
            TagImplication.implied_tag_id == tag_id_query(is_tag(implied)).scalar_subquery(),
        )
        with self._database.session() as session:
            removed = session.execute(query).rowcount
            session.commit()
            return removed > 0

    def owned_tags(self, owner: str) -> list[TagName]:
        """The tags that copyright tag owns, by namespace and name."""
        query = (
            select(Namespace.name, Tag.name)
            .join(Namespace, Tag.namespace_id == Namespace.id)
            .where(owned_by(owner))
            .order_by(Namespace.name, Tag.name)
        )
        with self._database.session() as session:
            return [TagName(namespace, name, owner) for namespace, name in session.execute(query)]

    def copyright_owners(self) -> dict[str, str]:
        """Each copyright tag that has an owner, with its owner's name"""
        with self._database.session() as session:
            return stored_copyright_owners(session)

    def with_stored_owners(self, tags: list[TagName]) -> list[TagName]:
        """Copyright tags written without an owner, with the one they have: a copyright name is one tag."""
        owners = self.copyright_owners()
        return [_with_stored_owner(tag, owners) for tag in tags]

    def _checked_copyright_owners(self, tags: list[TagName]) -> list[TagName]:
        """As with_stored_owners(). Refuses another owner than an existing copyright tag has, as only an admin changes
        that, and an owner that has one itself. Raises 422 invalid_tag."""
        owners = self.copyright_owners()
        existing = set(self.owner_names())
        new_owners: dict[str, str] = {}
        for tag in tags:
            if tag.namespace != COPYRIGHT_NAMESPACE or tag.owner is None:
                continue

            if tag.owner == tag.name:
                detail = "A copyright tag cannot own itself."
                raise Problem(422, "invalid_tag", "Invalid tag owner", detail, tag=str(tag))

            if tag.name in existing:
                stored = owners.get(tag.name)
                if tag.owner != stored:
                    detail = (
                        f"copyright:{tag.name} has no owner. An admin sets one on its page." if stored is None
                        else f"copyright:{tag.name} belongs to {stored}. An admin changes that on its page."
                    )
                    raise Problem(422, "invalid_tag", "Invalid tag owner", detail, tag=str(tag))
            else:
                new_owners[tag.name] = tag.owner

        all_owners = owners | new_owners
        for name, owner in new_owners.items():
            if owner in all_owners:
                detail = (
                    f"copyright:{owner} belongs to {all_owners[owner]}: "
                    "a copyright tag that has an owner owns no other one."
                )
                raise Problem(422, "invalid_tag", "Invalid tag owner", detail, tag=f"copyright:{name}@{owner}")

        return [_with_stored_owner(tag, owners) for tag in tags]

    def set_copyright_owner(self, name: str, owner: str | None) -> None:
        """The copyright tag keeps its id, so the tags it owns stay its own; a new owner is made. Checked by the tag
        admin first."""
        with self._database.session() as session:
            owner_tag = None if owner is None else owner_tag_id(session, owner)
            copyright_id = select(Namespace.id).where(Namespace.name == COPYRIGHT_NAMESPACE).scalar_subquery()
            session.execute(
                update(Tag).where(Tag.namespace_id == copyright_id, Tag.name == name).values(owner_id=owner_tag)
            )
            session.commit()

    def owner_names(self) -> list[str]:
        """Every owner (copyright tag), by name: suggestions where an owner is typed."""
        query = (
            select(Tag.name)
            .join(Namespace, Tag.namespace_id == Namespace.id)
            .where(Namespace.name == COPYRIGHT_NAMESPACE)
            .order_by(Tag.name)
        )
        with self._database.session() as session:
            return list(session.scalars(query))

    def has_namesakes(self, tag: TagName) -> bool:
        """Whether another tag has its namespace and name: another owner's, or the one without owner."""
        # Not ~is_tag(tag): for an owned tag that is NULL, not true, on the namesake without owner
        another_owner = (
            Tag.owner_id.is_not(None) if tag.owner is None else Tag.owner_id.is_distinct_from(owner_id(tag.owner))
        )
        query = tag_id_query(Namespace.name == tag.namespace, Tag.name == tag.name, another_owner)
        with self._database.session() as session:
            return session.scalar(query.limit(1)) is not None

    def media_count(self, tag: TagName) -> int | None:
        """Counts all media, also hidden ones, but not deleted ones; None if the tag does not exist."""
        tags = select(_MEDIA_COUNT).select_from(Tag).join(Namespace, Tag.namespace_id == Namespace.id)
        with self._database.session() as session:
            if tag.namespace in SHARED_NAMESPACES:
                named = shared_name_counts(tag.namespace, SHARED_NAMES[tag.namespace] == tag.name)
                return session.scalar(select(named.subquery().c.media_count))

            return session.scalar(_with_deleted_links(tags).where(is_tag(tag)))

    def media_counts(self, tags: list[TagName]) -> list[TagCount]:
        """In a query for each kind: the viewer asks for every tag of the media item on screen."""
        if not tags:
            return []

        query = _with_deleted_links(
            with_owner(
                select(Namespace.name, Tag.name, Owner.name, _MEDIA_COUNT)
                .select_from(Tag)
                .join(Namespace, Tag.namespace_id == Namespace.id)
            )
        ).where(or_(*(is_tag(tag) for tag in dict.fromkeys(tags))))
        queries = [query]
        for shared, stored_name in SHARED_NAMES.items():
            names = [tag.name for tag in tags if tag.namespace == shared]
            if names:
                queries.append(shared_name_counts(shared, stored_name.in_(names)))

        with self._database.session() as session:
            counts = {
                TagName(namespace, name, owner): count
                for query in queries for namespace, name, owner, count in session.execute(query)
            }

        return [TagCount(tag, counts.get(tag, 0)) for tag in tags]

    def tag_page(
        self,
        prefix: str = "",
        namespace: str | None = None,
        limit: int = 20,
        is_hidden: Callable[[TagName], bool] | None = None,
        cursor: str | None = None,
        sort: TagSort = TagSort.MOST_USED,
        left_out: Collection[str] = (),
        more: Mapping[TagName, Callable[[], int]] | None = None,
    ) -> TagPage:
        """The prefix may include a namespace, and after a whole name an owner's: "character:hero@st" finds
        character:hero@studio_a. Tags for which `is_hidden` says so are left out (a restricted user's tags).
        `media_count` counts all media, also ones a restricted user cannot see, but not deleted ones. Media tagged
        meanwhile may skip or repeat a tag across pages; a cursor belongs to the sort of its page.
        left_out: namespaces. more: tags besides the stored ones, without owners, each with what counts its media;
        called only for those the prefix finds. Raises 422 validation_error for a damaged cursor."""
        after = None if cursor is None else _page_end(cursor)
        found = self._sorted_tags(prefix, namespace, limit + 1, is_hidden, after, sort, left_out, more or {})
        items = found[:limit]
        return TagPage(items, _cursor_after(items[-1]) if len(found) > limit else None)

    def create_tag(self, tag: TagName) -> None:
        """Also its owner, if new. A new rating is the strictest. Raises 409 already_exists."""
        with self._database.session() as session:
            owner_tag = None if tag.owner is None else owner_tag_id(session, tag.owner)
            level = None
            if tag.namespace == RATING_NAMESPACE:
                strictest = session.scalar(select(func.max(Tag.level)))
                level = 0 if strictest is None else strictest + 1

            try:
                if tag.namespace in SHARED_NAMESPACES:
                    new_shared_name_id(session, tag)
                else:
                    new_tag_id(session, tag.namespace, tag.name, owner_tag, level)

                session.commit()
            except IntegrityError:
                raise Problem(409, "already_exists", "Tag exists", f"The tag {tag} exists already.") from None

    def _sorted_tags(
        self,
        prefix: str,
        namespace: str | None,
        limit: int,
        is_hidden: Callable[[TagName], bool] | None,
        after: TagCount | None,
        sort: TagSort,
        left_out: Collection[str],
        more: Mapping[TagName, Callable[[], int]],
    ) -> list[TagCount]:
        """Tags used equally often by namespace and name; with `after`, the tags that come after that one."""
        prefix_namespace, name_prefix, owner_prefix = self._split_prefix(prefix)
        namespaces = {name for name in (prefix_namespace, namespace and namespace.lower()) if name}
        if len(namespaces) > 1:
            return []  # the namespace filter and the prefix's namespace disagree

        only_namespace = next(iter(namespaces), None)
        if only_namespace in left_out:
            return []

        if owner_prefix is not None:
            owned = self._owned_tags_starting(only_namespace, name_prefix, owner_prefix, is_hidden)
            return _sorted_after(owned, after, sort)[:limit]

        more_found = [
            TagCount(tag, count())
            for tag, count in more.items()
            if only_namespace in (None, tag.namespace) and tag.name.startswith(name_prefix)
        ]
        counted = _counted_names(only_namespace, name_prefix, left_out, more_found)
        media_count = counted.c.media_count
        by_name = (counted.c.namespace, counted.c.name, func.coalesce(counted.c.owner, ""))  # without owner first
        by_count = {TagSort.MOST_USED: [media_count.desc()], TagSort.LEAST_USED: [media_count.asc()]}.get(sort, [])
        query = select(counted).order_by(*by_count, *by_name)
        if after is not None:
            later = tuple_(*by_name) > tuple_(after.tag.namespace, after.tag.name, after.tag.owner or "")
            if sort != TagSort.NAME:
                same_count = media_count == after.media_count
                further = media_count < after.media_count
                if sort == TagSort.LEAST_USED:
                    further = media_count > after.media_count

                later = or_(further, and_(same_count, later))

            query = query.where(later)

        # Hidden tags are dropped after reading, so more rows are read until the page is full.
        found: list[TagCount] = []
        batch_size = limit if is_hidden is None else limit * 4
        offset = 0
        with self._database.session() as session:
            while len(found) < limit:
                rows = session.execute(query.limit(batch_size).offset(offset)).all()
                for namespace_name, tag_name, owner, count in rows:
                    tag = TagName(namespace_name, tag_name, owner)
                    if is_hidden is None or not is_hidden(tag):
                        found.append(TagCount(tag, count))

                if len(rows) < batch_size:
                    break

                offset += batch_size

        return found[:limit]

    def _owned_tags_starting(
        self, namespace: str | None, name: str, owner_prefix: str, is_hidden: Callable[[TagName], bool] | None
    ) -> list[TagCount]:
        """name@owner for each owner whose name starts so, also the studio of a game that owns name@game
        (hero@sample_studio for hero@sample_game), as a search finds them: counted by the media it would find. Few:
        the name is a whole one."""
        owners_owner = aliased(Tag)
        query = (
            with_owner(select(Tag.id, Namespace.name, Owner.name, owners_owner.name))
            .join(Namespace, Tag.namespace_id == Namespace.id)
            .outerjoin(owners_owner, owners_owner.id == Owner.owner_id)
            .where(Tag.name == name, Tag.owner_id.is_not(None))
        )
        if namespace is not None:
            query = query.where(Namespace.name == namespace)

        tag_ids: dict[TagName, set[int]] = {}
        with self._database.session() as session:
            for tag_id, namespace_name, owner, studio in session.execute(query):
                for found in (owner, studio):
                    if found is not None and found.startswith(owner_prefix):
                        tag_ids.setdefault(TagName(namespace_name, name, found), set()).add(tag_id)

            counts = {
                tag: session.scalar(
                    select(func.count(item_tag.c.item_id.distinct()))
                    .join(MediaItem, MediaItem.id == item_tag.c.item_id)
                    .where(item_tag.c.tag_id.in_(ids), NOT_DELETED)
                ) or 0
                for tag, ids in tag_ids.items()
            }

        return [TagCount(tag, count) for tag, count in counts.items() if is_hidden is None or not is_hidden(tag)]

    def _check_fixed_values(self, tags: list[TagName], texts: list[str]) -> None:
        fixed_values = self.fixed_values()
        for tag, text in zip(tags, texts):
            allowed = fixed_values.get(tag.namespace)
            if allowed is not None and tag.name not in allowed:
                raise Problem(
                    422,
                    "invalid_tag",
                    "Invalid tag",
                    f"{tag.namespace} is one of: {', '.join(allowed)}. An admin can add more on the namespace's page.",
                    tag=text,
                )

    def _split_prefix(self, prefix: str) -> tuple[str | None, str, str | None]:
        """The namespace, None for all of them; the start of the name; and that of the owner's, None without '@': with
        it, the name is a whole one."""
        namespace, separator, rest = prefix.partition(":")
        if not separator or namespace.strip().lower() not in self.namespace_names():
            namespace, rest = "", prefix

        name, owner = split_owner(rest)
        if owner is not None:
            name, owner = name.rstrip(), normalized_name_prefix(owner)

        return namespace.strip().lower() or None, normalized_name_prefix(name), owner

    def namespace_names(self) -> set[str]:
        with self._database.session() as session:
            return set(session.scalars(select(Namespace.name)))

    def single_value_namespace_names(self) -> set[str]:
        with self._database.session() as session:
            return set(session.scalars(select(Namespace.name).where(Namespace.single_value.is_(True))))

    def read_only_namespace_names(self) -> set[str]:
        with self._database.session() as session:
            return set(session.scalars(select(Namespace.name).where(Namespace.user_editable.is_(False))))

    def folder_namespace_names(self) -> set[str]:
        """Not the server's own (a file has several), nor copyright, which changes with the other tags' owners; read
        here, as list_namespaces() asks the path template."""
        with self._database.session() as session:
            names = session.scalars(select(Namespace.name).where(Namespace.user_editable.is_(True)))
            return set(names) - {COPYRIGHT_NAMESPACE}

    def list_namespaces(self) -> list[NamespaceInfo]:
        """Built-in namespaces first, then the others in the order they were created."""
        path_namespaces = self._path_template_namespaces()
        fixed_values = self.fixed_values()
        with self._database.session() as session:
            namespaces = session.scalars(select(Namespace).order_by(Namespace.id))
            return [_namespace_info(namespace, path_namespaces, fixed_values) for namespace in namespaces]

    def create_namespace(self, name: str, single_value: bool) -> NamespaceInfo:
        name = normalized_namespace_name(name)
        namespace = Namespace(name=name, single_value=single_value, is_builtin=False, created_at=utc_now())
        with self._database.session() as session:
            session.add(namespace)
            try:
                session.commit()
            except IntegrityError:
                raise Problem(
                    409, "already_exists", "Namespace exists", f"A namespace {name!r} exists already."
                ) from None

            return _namespace_info(namespace, self._path_template_namespaces(), {})  # a new one has no fixed values

    def check_namespace_removable(self, name: str) -> None:
        """Custom namespaces that the path template does not use. Raises 404 not_found or 409 namespace_in_use."""
        with self._database.session() as session:
            namespace = session.scalars(select(Namespace).where(Namespace.name == name)).one_or_none()
            if namespace is None:
                raise Problem(404, "not_found", "Namespace not found")

            reason = self._reason_namespace_is_in_use(namespace)
            if reason is not None:
                raise Problem(409, "namespace_in_use", "Namespace is in use", reason)

    def namespace_usage(self, name: str) -> tuple[int, int]:
        """How many tags it has, and how many items have one of them."""
        if name in SHARED_NAMESPACES:
            with self._database.session() as session:
                return shared_name_usage(session, name)

        tag_ids = tag_id_query(Namespace.name == name)
        media_count = (
            select(func.count(item_tag.c.item_id.distinct()))
            .join(MediaItem, MediaItem.id == item_tag.c.item_id)
            .where(item_tag.c.tag_id.in_(tag_ids), NOT_DELETED)
        )
        with self._database.session() as session:
            tag_count = session.scalar(select(func.count()).select_from(tag_ids.subquery())) or 0
            return tag_count, session.scalar(media_count) or 0

    def delete_namespace(self, name: str) -> None:
        """A removable namespace (check_namespace_removable()) without tags; the tag admin takes its tags first."""
        self.check_namespace_removable(name)
        with self._database.session() as session:
            namespace = session.scalars(select(Namespace).where(Namespace.name == name)).one()
            if session.scalar(select(exists().where(Tag.namespace_id == namespace.id))):
                raise Problem(409, "namespace_in_use", "Namespace is in use", "It still has tags.")

            session.delete(namespace)
            session.commit()

    def _reason_namespace_is_in_use(self, namespace: Namespace) -> str | None:
        if namespace.is_builtin:
            return "Built-in namespaces cannot be deleted."

        if namespace.name in self._path_template_namespaces():
            return "The library's path template uses this namespace."

        return None


def _with_stored_owner(tag: TagName, copyright_owners: dict[str, str]) -> TagName:
    """A copyright tag written without an owner, with the one it has"""
    if tag.namespace == COPYRIGHT_NAMESPACE and tag.owner is None and tag.name in copyright_owners:
        return TagName(COPYRIGHT_NAMESPACE, tag.name, copyright_owners[tag.name])

    return tag


def _parsed_tag(text: str, namespace_names: set[str], with_owners: set[str]) -> TagName:
    namespace, rest = split_tag(text, namespace_names)
    name, owner = split_owner(rest)
    owner = None if owner is None else normalized_owner_name(owner, text)
    tag = TagName(namespace, normalized_tag_name(name), owner)
    if tag.owner is not None and namespace not in with_owners:
        raise Problem(422, "invalid_tag", "Invalid tag", f"Tags in {namespace} cannot have an owner.", tag=text)

    return tag


def _namespace_info(
    namespace: Namespace, path_namespaces: frozenset[str], fixed_values: dict[str, list[str]]
) -> NamespaceInfo:
    allowed_values = fixed_values.get(namespace.name)
    return NamespaceInfo(
        name=namespace.name,
        single_value=namespace.single_value,
        is_builtin=namespace.is_builtin,
        in_path_template=namespace.name in path_namespaces,
        user_editable=namespace.user_editable,
        allowed_values=None if allowed_values is None else tuple(allowed_values),
    )


def _sort_key(tag_count: TagCount, sort: TagSort) -> tuple[int | str, ...]:
    """As _sorted_tags() orders them in the database"""
    by_name = (tag_count.tag.namespace, tag_count.tag.name, tag_count.tag.owner or "")
    if sort == TagSort.MOST_USED:
        return (-tag_count.media_count, *by_name)

    return (tag_count.media_count, *by_name) if sort == TagSort.LEAST_USED else by_name


def _sorted_after(tags: list[TagCount], after: TagCount | None, sort: TagSort) -> list[TagCount]:
    ordered = sorted(tags, key=lambda one: _sort_key(one, sort))
    return [one for one in ordered if after is None or _sort_key(one, sort) > _sort_key(after, sort)]


def _cursor_after(last: TagCount) -> str:
    """{"count": <its media count>, "tag": "<namespace>:<name>"} of the page's last tag."""
    return encode_cursor({"count": last.media_count, "tag": str(last.tag)})


def _page_end(cursor: str) -> TagCount:
    try:
        content = decode_cursor(cursor)
        count, text = content["count"], content["tag"]
        namespace, separator, rest = text.partition(":")
        if not isinstance(count, int) or not separator:
            raise ValueError

        return TagCount(TagName(namespace, *split_owner(rest)), count)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise validation_error("query.cursor", "Use next_cursor of the previous page.") from None


def _counted_names(
    namespace: str | None, prefix: str, left_out: Collection[str], more: Iterable[TagCount]
) -> Subquery:
    """The tags, authors, categories and albums whose name starts so, of a namespace or all but those left out, each
    with its count; and more, as they are. left_out: of authors, categories and albums only."""
    queries = []
    if namespace not in SHARED_NAMESPACES:
        tags = _with_deleted_links(
            with_owner(
                select(
                    Namespace.name.label("namespace"), Tag.name.label("name"), Owner.name.label("owner"), _MEDIA_COUNT
                ).join(Namespace, Tag.namespace_id == Namespace.id)
            )
        )
        if namespace is not None:
            tags = tags.where(Namespace.name == namespace)

        queries.append(tags.where(name_starts_with(prefix)) if prefix else tags)

    for shared, stored_name in SHARED_NAMES.items():
        if namespace in (None, shared) and shared not in left_out:
            queries.append(shared_name_counts(shared, name_starts_with(prefix, stored_name)))

    queries += [
        select(literal(one.tag.namespace), literal(one.tag.name), literal(None, String), literal(one.media_count))
        for one in more
    ]
    return union_all(*queries).subquery("counted")


def _with_deleted_links(query: Select) -> Select:
    """For a query of tags that uses _MEDIA_COUNT"""
    return query.outerjoin(_DELETED_LINKS, _DELETED_LINKS.c.tag_id == Tag.id)


def implied_tags(tags: list[TagName], implications: dict[TagName, list[TagName]]) -> list[TagName]:
    """What the tags imply, followed to the end (house → building → structure), in the order found; also those of
    the tags themselves that another implies, so that two implied values of a namespace show."""
    found: dict[TagName, None] = {}
    followed = set(tags)
    waiting = list(tags)
    while waiting:
        for implied in implications.get(waiting.pop(0), []):
            found[implied] = None
            if implied not in followed:
                followed.add(implied)
                waiting.append(implied)

    return list(found)


Implication = tuple[TagName, TagName]  # a tag and a tag it implies


@dataclass(frozen=True)
class MergedImplications:
    implications: dict[TagName, list[TagName]]  # after the merge, without the old tag
    dropped: list[Implication]  # as they were before it: some may name the old tag


def merged_implications(
    implications: dict[TagName, list[TagName]],
    old: TagName,
    new: TagName,
    single_value: set[str],
    items: list[list[TagName]],
) -> MergedImplications:
    """The implications once old is renamed to new, or merged into it; items are the tags of the media that have
    either. The new tag's implications win: old's own ones go over unless the new tag would then imply two values of a
    single-value namespace (then none of them does); those pointing at old point at new. A moved one is dropped if it
    would repeat one, point at itself or close a cycle. A value the new tag implies wins over another value of its
    namespace that a tag reaching it, or another tag of such an item, implies: those implications are dropped."""
    rows = [(tag, implied) for tag, implied_list in implications.items() for implied in implied_list]
    kept = [row for row in rows if old not in row]
    dropped: list[Implication] = []
    origins: dict[Implication, Implication] = {}  # a moved implication: as it was

    def move(moving: list[Implication]) -> list[Implication]:
        """Those that cannot move go to dropped."""
        moved: list[Implication] = []
        for row in moving:
            tag, implied = (new if part == old else part for part in row)
            graph = _implication_graph(kept + moved)
            if tag == implied or (tag, implied) in kept + moved or tag in implied_tags([implied], graph):
                dropped.append(row)
            else:
                moved.append((tag, implied))
                origins[(tag, implied)] = row

        return moved

    own = [row for row in rows if row[0] == old]
    with_own = kept + move(own)
    if conflicting_values(implied_tags([new], _implication_graph(with_own)), single_value) is None:
        kept = with_own
    else:
        dropped = list(own)  # the new tag's own implications win
        origins.clear()
    kept += move([row for row in rows if row[1] == old])

    graph = _implication_graph(kept)
    winners = {tag.namespace: tag for tag in implied_tags([new], graph) if tag.namespace in single_value}
    reaching_new = [[tag] for tag in graph if new in implied_tags([tag], graph)]
    with_new = [renamed for tags in items if new in (renamed := [new if tag == old else tag for tag in tags])]
    clashing: set[Implication] = set()
    for tags in reaching_new + with_new:
        reached = set(tags) | set(implied_tags(tags, graph))
        clashing |= {
            (tag, implied)
            for tag, implied in kept
            if tag in reached and implied.namespace in winners and implied != winners[implied.namespace]
        }
    dropped += [origins.get(row, row) for row in kept if row in clashing]
    return MergedImplications(_implication_graph([row for row in kept if row not in clashing]), dropped)


def _implication_graph(rows: list[Implication]) -> dict[TagName, list[TagName]]:
    graph: dict[TagName, list[TagName]] = {}
    for tag, implied in rows:
        graph.setdefault(tag, []).append(implied)

    return graph


def conflicting_values(implied: list[TagName], single_value: set[str]) -> tuple[str, list[TagName]] | None:
    """A single-value namespace of which the implied tags hold more than one value, with those values."""
    values: dict[str, list[TagName]] = {}
    for tag in implied:
        if tag.namespace in single_value:
            values.setdefault(tag.namespace, []).append(tag)

    return next(((namespace, found) for namespace, found in values.items() if len(found) > 1), None)
