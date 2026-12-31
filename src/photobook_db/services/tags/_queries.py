# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Query parts for tags with their owners, shared with the media service, which stores the media's tags."""

from sqlalchemy import ColumnElement, ScalarSelect, Select, and_, func, or_, select, union_all
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased

from photobook_db.db.models import Album, MediaItem, Namespace, Tag, TagImplication, item_tag, media_tag
from photobook_db.services.tags._names import TagName
from photobook_db.utils.time import utc_now

ALBUM_NAMESPACE = "album"  # its tags are albums, whose media keep an order
AUTHOR_NAMESPACE = "author"
CATEGORY_NAMESPACE = "category"  # single-valued; the tagger learns and tags each category on its own
COPYRIGHT_NAMESPACE = "copyright"  # its tags are the owners of other tags
SHARED_NAMESPACES = (AUTHOR_NAMESPACE, CATEGORY_NAMESPACE)  # a media's variants have these together

_LAST_CHARACTER = "\U0010ffff"  # sorts after every other character

# A tag's owner, joined by with_owner()
Owner = aliased(Tag, name="owner")

_Variant = aliased(MediaItem, name="variant")
# Every tag of every item: its own, and those it shares with its variants; not its category, which is no row of Tag
tag_links = union_all(
    select(item_tag.c.item_id, item_tag.c.tag_id, item_tag.c.origin),
    select(_Variant.id, media_tag.c.tag_id, media_tag.c.origin).join(
        media_tag, media_tag.c.media_id == _Variant.media_id
    ),
).subquery("tag_link")


def with_owner(query: Select) -> Select:
    """For a query that selects from Tag: Owner.name is then the owner's name, or None."""
    return query.outerjoin(Owner, Owner.id == Tag.owner_id)


def owner_sort_key() -> ColumnElement[str]:
    """Tags without an owner first"""
    return func.coalesce(Owner.name, "")


def tag_id_query(*conditions: ColumnElement[bool]) -> Select[tuple[int]]:
    """The ids of the tags that match, e.g. is_tag(tag); the conditions may also use their Namespace."""
    return select(Tag.id).join(Namespace, Tag.namespace_id == Namespace.id).where(*conditions)


def is_tag(tag: TagName) -> ColumnElement[bool]:
    """For a query joining Tag with its Namespace."""
    return and_(Namespace.name == tag.namespace, Tag.name == tag.name, owned_by(tag.owner))


def name_starts_with(prefix: str, name: InstrumentedAttribute[str] = Tag.name) -> ColumnElement[bool]:
    """A range, which uses the index. Not LIKE: '_' is in many tag names and would be a wildcard there."""
    return and_(name >= prefix, name < prefix + _LAST_CHARACTER)


def owned_by(owner: str | None) -> ColumnElement[bool]:
    return Tag.owner_id.is_(None) if owner is None else Tag.owner_id == owner_id(owner)


def owned_through(owner: str) -> ColumnElement[bool]:
    """Owned by that copyright tag, or by one that it owns: hero@sample_game for sample_studio, if the game is the
    studio's. As a search finds them."""
    owner_tag = aliased(Tag)
    owner_namespace = aliased(Namespace)
    owners = (
        select(owner_tag.id)
        .join(owner_namespace, owner_namespace.id == owner_tag.namespace_id)
        .where(
            owner_namespace.name == COPYRIGHT_NAMESPACE,
            or_(owner_tag.name == owner, owner_tag.owner_id == owner_id(owner)),
        )
    )
    return Tag.owner_id.in_(owners)


def stored_copyright_owners(session: Session) -> dict[str, str]:
    """Each copyright tag that has an owner, with its owner's name"""
    owner_namespace = aliased(Namespace)
    query = (
        with_owner(select(Tag.name, Owner.name).join(owner_namespace, owner_namespace.id == Tag.namespace_id))
        .where(owner_namespace.name == COPYRIGHT_NAMESPACE, Tag.owner_id.is_not(None))
    )
    return {name: owner for name, owner in session.execute(query)}


def owner_copyright_tags(tag: TagName, copyright_owners: dict[str, str]) -> list[TagName]:
    """The copyright tags a tag brings: its owner's, as stored, and that owner's owner's (hero@sample_game brings
    copyright:sample_game@sample_studio and copyright:sample_studio)."""
    if tag.owner is None:
        return []

    owners_owner = copyright_owners.get(tag.owner)
    owner = TagName(COPYRIGHT_NAMESPACE, tag.owner, owners_owner)
    return [owner] if owners_owner is None else [owner, TagName(COPYRIGHT_NAMESPACE, owners_owner)]


def owner_id(owner: str) -> ScalarSelect[int]:
    """The id of the copyright tag of that name; NULL if there is none."""
    owner_tag = aliased(Tag)
    owner_namespace = aliased(Namespace)
    return (
        select(owner_tag.id)
        .join(owner_namespace, owner_namespace.id == owner_tag.namespace_id)
        .where(owner_namespace.name == COPYRIGHT_NAMESPACE, owner_tag.name == owner)
        .scalar_subquery()
    )


def owner_tag_id(session: Session, owner: str) -> int:
    """The copyright tag of that name, created if it does not exist yet. Does not commit."""
    copyright_id = session.scalar(select(Namespace.id).where(Namespace.name == COPYRIGHT_NAMESPACE))
    existing = session.scalar(select(Tag.id).where(Tag.namespace_id == copyright_id, Tag.name == owner))
    if existing is not None:
        return existing

    return new_tag_id(session, COPYRIGHT_NAMESPACE, owner)


def stored_tag_id(session: Session, tag: TagName) -> int:
    """Created, with its owner, if it does not exist yet. Does not commit."""
    namespace_id = session.scalar(select(Namespace.id).where(Namespace.name == tag.namespace))
    owner_id = None if tag.owner is None else owner_tag_id(session, tag.owner)
    existing = session.scalar(
        select(Tag.id).where(Tag.namespace_id == namespace_id, Tag.name == tag.name, Tag.owner_id.is_(owner_id))
    )
    if existing is not None:
        return existing

    return new_tag_id(session, tag.namespace, tag.name, owner_id)


def new_tag_id(
    session: Session, namespace: str, name: str, owner_id: int | None = None, level: int | None = None
) -> int:
    """The only place that makes tags: an album: tag comes with its album. Does not commit; fails with IntegrityError if
    the tag exists. Not for categories, which are no rows of Tag."""
    if namespace == CATEGORY_NAMESPACE:
        raise ValueError(f"A category is not stored as a tag: {name}")

    namespace_id = session.scalar(select(Namespace.id).where(Namespace.name == namespace))
    tag = Tag(namespace_id=namespace_id, name=name, owner_id=owner_id, level=level)
    session.add(tag)
    session.flush()
    if namespace == ALBUM_NAMESPACE:
        session.add(Album(tag_id=tag.id, name=default_album_name(name), created_at=utc_now()))
        session.flush()

    return tag.id


def default_album_name(tag_name: str) -> str:
    """Until somebody names it: vacation_2015 → vacation 2015"""
    return tag_name.replace("_", " ")


def stored_implications(session: Session) -> dict[TagName, list[TagName]]:
    """Each tag that implies others, with the tags it implies directly, in the order they were added. Read whole: an
    admin sets a few. Through the caller's session, so that it sees the changes of its transaction."""
    implied = aliased(Tag)
    implied_namespace = aliased(Namespace)
    implied_owner = aliased(Tag)
    query = (
        with_owner(
            select(Namespace.name, Tag.name, Owner.name, implied_namespace.name, implied.name, implied_owner.name)
            .select_from(TagImplication)
            .join(Tag, Tag.id == TagImplication.tag_id)
            .join(Namespace, Namespace.id == Tag.namespace_id)
        )
        .join(implied, implied.id == TagImplication.implied_tag_id)
        .join(implied_namespace, implied_namespace.id == implied.namespace_id)
        .outerjoin(implied_owner, implied_owner.id == implied.owner_id)
        .order_by(TagImplication.created_at, implied.id)
    )
    found: dict[TagName, list[TagName]] = {}
    for namespace, name, owner, implied_ns, implied_name, implied_owner_name in session.execute(query):
        tag = TagName(namespace, name, owner)
        found.setdefault(tag, []).append(TagName(implied_ns, implied_name, implied_owner_name))

    return found
