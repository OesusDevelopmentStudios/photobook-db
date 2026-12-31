# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The categories in the database. They are no rows of the tag table, though the services and the API name one as a tag,
category:photo."""

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from photobook_db.db.models import Category, Media, MediaItem

# As the tags' items are counted: all, which SQLite counts in the indexes alone, less the few deleted ones
_ITEM_COUNT = (
    select(func.count())
    .select_from(MediaItem)
    .join(Media, Media.id == MediaItem.media_id)
    .where(Media.category_id == Category.id)
    .correlate(Category)
    .scalar_subquery()
)
_DELETED_ITEMS = (
    select(Media.category_id, func.count().label("item_count"))
    .join(MediaItem, MediaItem.media_id == Media.id)
    .where(MediaItem.deletion_id.is_not(None))
    .group_by(Media.category_id)
    .subquery("deleted_items")
)


def category_id_of(session: Session, name: str) -> int | None:
    return session.scalar(select(Category.id).where(Category.name == name))


def stored_category_id(session: Session, name: str) -> int:
    """Created if it does not exist yet. Does not commit."""
    existing = category_id_of(session, name)
    return new_category_id(session, name) if existing is None else existing


def new_category_id(session: Session, name: str) -> int:
    """Does not commit; fails with IntegrityError if the category exists."""
    category = Category(name=name)
    session.add(category)
    session.flush()
    return category.id


def category_counts(session: Session, *conditions: ColumnElement[bool]) -> dict[str, int]:
    """By the name of each category that matches: how many items it has, without deleted ones."""
    count = _ITEM_COUNT - func.coalesce(_DELETED_ITEMS.c.item_count, 0)
    query = select(Category.name, count).outerjoin(_DELETED_ITEMS, _DELETED_ITEMS.c.category_id == Category.id)
    return dict(session.execute(query.where(*conditions)).all())
