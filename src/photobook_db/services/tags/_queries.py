# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Query parts for tags with their owners, shared with the media service, which stores the media's tags."""

from sqlalchemy import ColumnElement, ScalarSelect, Select, and_, func, select
from sqlalchemy.orm import Session, aliased

from photobook_db.db.models import Namespace, Tag
from photobook_db.services.tags._names import TagName

COPYRIGHT_NAMESPACE = "copyright"  # its tags are the owners of other tags

# A tag's owner, joined by with_owner()
Owner = aliased(Tag, name="owner")


def with_owner(query: Select) -> Select:
    """For a query that selects from Tag: Owner.name is then the owner's name, or None."""
    return query.outerjoin(Owner, Owner.id == Tag.owner_id)


def owner_sort_key() -> ColumnElement[str]:
    """Tags without an owner first"""
    return func.coalesce(Owner.name, "")


def is_tag(tag: TagName) -> ColumnElement[bool]:
    """For a query joining Tag with its Namespace."""
    return and_(Namespace.name == tag.namespace, Tag.name == tag.name, owned_by(tag.owner))


def owned_by(owner: str | None) -> ColumnElement[bool]:
    return Tag.owner_id.is_(None) if owner is None else Tag.owner_id == owner_id(owner)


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

    tag = Tag(namespace_id=copyright_id, name=owner)
    session.add(tag)
    session.flush()
    return tag.id


def stored_tag_id(session: Session, tag: TagName) -> int:
    """Created, with its owner, if it does not exist yet. Does not commit."""
    namespace_id = session.scalar(select(Namespace.id).where(Namespace.name == tag.namespace))
    owner_id = None if tag.owner is None else owner_tag_id(session, tag.owner)
    existing = session.scalar(
        select(Tag.id).where(Tag.namespace_id == namespace_id, Tag.name == tag.name, Tag.owner_id.is_(owner_id))
    )
    if existing is not None:
        return existing

    new_tag = Tag(namespace_id=namespace_id, name=tag.name, owner_id=owner_id)
    session.add(new_tag)
    session.flush()
    return new_tag.id
