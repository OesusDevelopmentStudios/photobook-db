# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The authors and categories in the database, which a media's variants have together. They are no rows of the tag
table, though the services and the API name one as a tag, author:sample_artist or category:photo."""

from sqlalchemy import ColumnElement, ScalarSelect, Select, String, Subquery, func, literal, null, select
from sqlalchemy.orm import Session

from photobook_db.db.models import NOT_DELETED, Author, Category, Media, MediaItem, media_author
from photobook_db.services.tags._names import TagName
from photobook_db.services.tags._queries import AUTHOR_NAMESPACE, CATEGORY_NAMESPACE

# By namespace: the table of the names, and which media has which, as columns of one other table
SHARED_NAME_TABLES: dict[str, type[Author] | type[Category]] = {AUTHOR_NAMESPACE: Author, CATEGORY_NAMESPACE: Category}
_LINKS = {
    AUTHOR_NAMESPACE: (media_author.c.author_id, media_author.c.media_id),
    CATEGORY_NAMESPACE: (Media.__table__.c.category_id, Media.__table__.c.id),
}


# As the tags' items are counted: all, which SQLite counts in the indexes alone, less the few deleted ones
def _item_count(namespace: str) -> ScalarSelect[int]:
    name_id, media_id = _LINKS[namespace]
    table = SHARED_NAME_TABLES[namespace]
    items = select(func.count()).select_from(MediaItem).join(name_id.table, media_id == MediaItem.media_id)
    return items.where(name_id == table.id).correlate(table).scalar_subquery()


def _deleted_items(namespace: str) -> Subquery:
    name_id, media_id = _LINKS[namespace]
    return (
        select(name_id.label("name_id"), func.count().label("item_count"))
        .join(MediaItem, MediaItem.media_id == media_id)
        .where(MediaItem.deletion_id.is_not(None))
        .group_by(name_id + 0)  # not the plain column: SQLite would go through all links in the order of its index
        .subquery(f"deleted_{namespace}")
    )


def shared_name_counts(
    namespace: str, *conditions: ColumnElement[bool]
) -> Select[tuple[str, str, str | None, int]]:
    """For each name there that matches: its namespace, itself, no owner, and how many items have it, without deleted
    ones. The columns are called as those of a tag's count."""
    table = SHARED_NAME_TABLES[namespace]
    deleted = _deleted_items(namespace)
    count = _item_count(namespace) - func.coalesce(deleted.c.item_count, 0)
    return (
        select(
            literal(namespace).label("namespace"),
            table.name.label("name"),
            null().cast(String).label("owner"),
            count.label("media_count"),
        )
        .outerjoin(deleted, deleted.c.name_id == table.id)
        .where(*conditions)
    )


def media_with_names(namespace: str, *conditions: ColumnElement[bool]) -> Select[tuple[int]]:
    """The ids of the media with an author, or a category, that matches. Finds the names first, then their media: both
    steps use an index."""
    name_id, media_id = _LINKS[namespace]
    return select(media_id).where(name_id.in_(select(SHARED_NAME_TABLES[namespace].id).where(*conditions)))


def items_with_shared_tag(tag: TagName) -> Select[tuple[int]]:
    """The ids of the items of that author or category, deleted ones too"""
    media_ids = media_with_names(tag.namespace, SHARED_NAME_TABLES[tag.namespace].name == tag.name)
    return select(MediaItem.id).where(MediaItem.media_id.in_(media_ids))


def shared_name_usage(session: Session, namespace: str) -> tuple[int, int]:
    """How many names there are, and how many items have one or more of them, without deleted ones"""
    names = session.scalar(select(func.count()).select_from(SHARED_NAME_TABLES[namespace])) or 0
    items = select(func.count(MediaItem.id)).where(MediaItem.media_id.in_(media_with_names(namespace)), NOT_DELETED)
    return names, session.scalar(items) or 0


def shared_name_id(session: Session, tag: TagName) -> int | None:
    table = SHARED_NAME_TABLES[tag.namespace]
    return session.scalar(select(table.id).where(table.name == tag.name))


def stored_shared_name_id(session: Session, tag: TagName) -> int:
    """Created if it does not exist yet. Does not commit."""
    existing = shared_name_id(session, tag)
    return new_shared_name_id(session, tag) if existing is None else existing


def new_shared_name_id(session: Session, tag: TagName) -> int:
    """Does not commit; fails with IntegrityError if the author or category exists."""
    row = SHARED_NAME_TABLES[tag.namespace](name=tag.name)
    session.add(row)
    session.flush()
    return row.id
