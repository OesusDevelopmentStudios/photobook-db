# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tags of media, and the tags the tagger may not give them, in the database. Nothing here commits."""

from collections.abc import Collection, Iterable, Mapping
from datetime import datetime

from sqlalchemy import Integer, Select, and_, bindparam, delete, insert, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from photobook_db.db.models import (
    Album, Author, AutoTagBlock, Category, Media, MediaItem, Namespace, Tag, TagImplication, album_media, item_tag,
    media_author,
)
from photobook_db.services.albums import delete_emptied_albums
from photobook_db.services.media._album_order import add_to_albums, albums_of
from photobook_db.services.media._tag_rules import TagChange
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    AUTHOR_NAMESPACE,
    CATEGORY_NAMESPACE,
    SHARED_NAMESPACES,
    Owner,
    TagName,
    stored_shared_name_id,
    stored_tag_id,
    with_owner,
)
from photobook_db.utils.time import utc_now


def tags_with_origins_of(
    session: Session, item_ids: list[int] | Select[tuple[int]]
) -> dict[int, list[tuple[TagName, str]]]:
    """With the authors, albums and the category, which are always a human's. By namespace and name, a tag without owner
    first. A query for the ids avoids SQLite's limit on the number of values in one statement."""
    tag_rows = session.execute(
        with_owner(
            select(item_tag.c.item_id, Namespace.name, Tag.name, Owner.name, item_tag.c.origin)
            .join(Tag, Tag.namespace_id == Namespace.id)
            .join(item_tag, item_tag.c.tag_id == Tag.id)
        ).where(item_tag.c.item_id.in_(item_ids))
    )
    tags: dict[int, list[tuple[TagName, str]]] = {}
    for item_id, namespace, name, owner, origin in tag_rows:
        tags.setdefault(item_id, []).append((TagName(namespace, name, owner), origin))

    authors = (
        select(MediaItem.id, Author.name)
        .join(media_author, media_author.c.media_id == MediaItem.media_id)
        .join(Author, Author.id == media_author.c.author_id)
        .where(MediaItem.id.in_(item_ids))
    )
    categories = (
        select(MediaItem.id, Category.name)
        .join(Media, Media.id == MediaItem.media_id)
        .join(Category, Category.id == Media.category_id)
        .where(MediaItem.id.in_(item_ids))
    )
    albums = (
        select(MediaItem.id, Album.tag)
        .join(album_media, album_media.c.media_id == MediaItem.media_id)
        .join(Album, Album.id == album_media.c.album_id)
        .where(MediaItem.id.in_(item_ids))
    )
    shared = ((AUTHOR_NAMESPACE, authors), (CATEGORY_NAMESPACE, categories), (ALBUM_NAMESPACE, albums))
    for namespace, query in shared:
        for item_id, name in session.execute(query):
            tags.setdefault(item_id, []).append((TagName(namespace, name), "user"))

    for of_item in tags.values():
        of_item.sort(key=lambda found: (found[0].namespace, found[0].name, found[0].owner or ""))

    return tags


def tags_of(session: Session, item_ids: list[int] | Select[tuple[int]]) -> dict[int, list[TagName]]:
    return {
        item_id: [tag for tag, _origin in tags] for item_id, tags in tags_with_origins_of(session, item_ids).items()
    }


def tag_ids_of(session: Session, tags: Iterable[TagName]) -> dict[TagName, int]:
    """Without authors, categories and albums, which have no such id. Creates the tags that do not exist yet."""
    return {tag: stored_tag_id(session, tag) for tag in dict.fromkeys(tags) if not is_shared(tag)}


def is_shared(tag: TagName) -> bool:
    """Whether a media's variants have it together"""
    return tag.namespace in SHARED_NAMESPACES


def shared_tags_of(session: Session, media_id: int) -> list[TagName]:
    """The authors, the category, then the albums"""
    authors = (
        select(Author.name)
        .join(media_author, media_author.c.author_id == Author.id)
        .where(media_author.c.media_id == media_id)
        .order_by(Author.name)
    )
    category = select(Category.name).join(Media, Media.category_id == Category.id).where(Media.id == media_id)
    names = [
        TagName(namespace, name)
        for namespace, query in ((AUTHOR_NAMESPACE, authors), (CATEGORY_NAMESPACE, category))
        for name in session.scalars(query)
    ]
    return names + albums_of(session, [media_id])


def set_authors_and_category(session: Session, media_id: int, tags: Collection[TagName]) -> None:
    """Those among the tags, in the place of those it has. Not for tags that its variants must follow: MediaService sees
    to that."""
    ids = {tag: stored_shared_name_id(session, tag) for tag in tags if tag.namespace != ALBUM_NAMESPACE}
    session.execute(delete(media_author).where(media_author.c.media_id == media_id))
    authors = [
        {"media_id": media_id, "author_id": author_id}
        for tag, author_id in ids.items() if tag.namespace == AUTHOR_NAMESPACE
    ]
    if authors:
        session.execute(insert(media_author), authors)

    category_id = next((found for tag, found in ids.items() if tag.namespace == CATEGORY_NAMESPACE), None)
    session.execute(update(Media).where(Media.id == media_id).values(category_id=category_id))


def add_tag_links(session: Session, links: list[tuple[int, TagName, str]], tag_ids: dict[TagName, int]) -> None:
    """links: item id, tag and origin, of tags the items do not have. A shared one goes to the item's media, once, and
    has no origin.
    tag_ids: as tag_ids_of() gives them"""
    own = [link for link in links if not is_shared(link[1])]
    if own:
        rows = [{"item_id": item_id, "tag_id": tag_ids[tag], "origin": origin} for item_id, tag, origin in own]
        session.execute(insert(item_tag), rows)

    _add_authors(session, [(item_id, tag) for item_id, tag, _origin in links if tag.namespace == AUTHOR_NAMESPACE])
    _set_categories(session, {item_id: tag.name for item_id, tag, _ in links if tag.namespace == CATEGORY_NAMESPACE})
    add_to_albums(session, [(item_id, tag) for item_id, tag, _origin in links if tag.namespace == ALBUM_NAMESPACE])


def _add_authors(session: Session, links: list[tuple[int, TagName]]) -> None:
    """To the items' media"""
    if not links:
        return

    ids = {tag: stored_shared_name_id(session, tag) for tag in {tag for _item_id, tag in links}}
    of_media = select(MediaItem.media_id, bindparam("link_author_id", type_=Integer)).where(
        MediaItem.id == bindparam("link_item_id")
    )
    added = sqlite_insert(media_author).from_select(["media_id", "author_id"], of_media).on_conflict_do_nothing()
    session.execute(added, [{"link_item_id": item_id, "link_author_id": ids[tag]} for item_id, tag in links])


def _remove_authors_and_albums(session: Session, links: list[tuple[int, TagName]]) -> None:
    """Those among the links, from the items' media"""
    media_of_item = select(MediaItem.media_id).where(MediaItem.id == bindparam("link_item_id")).scalar_subquery()
    link_name = bindparam("link_name")
    author_id = select(Author.id).where(Author.name == link_name).scalar_subquery()
    album_id = select(Album.id).where(Album.tag == link_name).scalar_subquery()
    by_author, in_album = media_author.c, album_media.c
    of_author = delete(media_author).where(by_author.author_id == author_id, by_author.media_id == media_of_item)
    of_album = delete(album_media).where(in_album.album_id == album_id, in_album.media_id == media_of_item)
    for namespace, statement in ((AUTHOR_NAMESPACE, of_author), (ALBUM_NAMESPACE, of_album)):
        removed = [
            {"link_item_id": item_id, "link_name": tag.name} for item_id, tag in links if tag.namespace == namespace
        ]
        if removed:
            session.execute(statement, removed)


def _set_categories(session: Session, names: Mapping[int, str | None]) -> None:
    """Of the items' media, by item id; None: it has none any more"""
    if not names:
        return

    ids = {
        name: None if name is None else stored_shared_name_id(session, TagName(CATEGORY_NAMESPACE, name))
        for name in set(names.values())
    }
    media = Media.__table__
    media_of_item = select(MediaItem.media_id).where(MediaItem.id == bindparam("of_item_id")).scalar_subquery()
    session.execute(
        update(media).where(media.c.id == media_of_item).values(category_id=bindparam("new_category_id")),
        [{"of_item_id": item_id, "new_category_id": ids[name]} for item_id, name in names.items()],
    )


def save_tag_changes(session: Session, changes: list[TagChange]) -> None:
    """In a few statements for all media, so that renaming a tag on thousands of media stays quick. A change of a
    shared tag is one of the media: the changes of its other variants, if they are here, say the same. An album that
    loses its last media is deleted."""
    if not changes:
        return

    tags = list(dict.fromkeys(
        tag for change in changes for tag in [*change.removed, *change.added, *change.marked, *change.blocked]
    ))
    tag_ids = tag_ids_of(session, tags)
    links = item_tag.c
    is_link = and_(links.item_id == bindparam("link_item_id"), links.tag_id == bindparam("link_tag_id"))
    all_removed = [(change.item_id, tag) for change in changes for tag in change.removed]
    _remove_authors_and_albums(session, all_removed)
    _set_categories(session, {item_id: None for item_id, tag in all_removed if tag.namespace == CATEGORY_NAMESPACE})
    removed = [
        {"link_item_id": item_id, "link_tag_id": tag_ids[tag]} for item_id, tag in all_removed if tag in tag_ids
    ]
    if removed:
        session.execute(delete(item_tag).where(is_link), removed)

    marked = [
        {"link_item_id": change.item_id, "link_tag_id": tag_ids[tag], "new_origin": origin}
        for change in changes for tag, origin in change.marked.items() if tag in tag_ids
    ]
    if marked:
        session.execute(update(item_tag).where(is_link).values(origin=bindparam("new_origin")), marked)

    added = [(change.item_id, tag, origin) for change in changes for tag, origin in change.added.items()]
    add_tag_links(session, added, tag_ids)

    left = {tag.name for _item_id, tag in all_removed if tag.namespace == ALBUM_NAMESPACE}
    if left:
        delete_emptied_albums(session, session.scalars(select(Album.id).where(Album.tag.in_(left))).all())

    _save_blocks(session, changes, tag_ids)

    # The table itself, not the MediaItem class: an ORM update would check every loaded MediaItem object.
    media_columns = MediaItem.__table__.c
    session.execute(
        update(MediaItem.__table__).where(media_columns.id == bindparam("changed_id")).values(updated_at=utc_now()),
        [{"changed_id": change.item_id} for change in changes],
    )


def _save_blocks(session: Session, changes: list[TagChange], tag_ids: dict[TagName, int]) -> None:
    table = AutoTagBlock.__table__  # the table itself: the ORM has no bulk delete with parameters
    blocks = [
        {"item_id": change.item_id, "tag_id": tag_ids[tag], "created_at": utc_now()}
        for change in changes for tag in change.blocked
    ]
    if blocks:
        session.execute(sqlite_insert(table).on_conflict_do_nothing(), blocks)

    # Each was added or marked, so its id is known; what variants share is never blocked
    unblocked = [
        {"block_item_id": change.item_id, "block_tag_id": tag_ids[tag]}
        for change in changes for tag in change.unblocked if tag in tag_ids
    ]
    if unblocked:
        is_block = and_(table.c.item_id == bindparam("block_item_id"), table.c.tag_id == bindparam("block_tag_id"))
        session.execute(delete(table).where(is_block), unblocked)


def blocks_of(session: Session, item_ids: list[int] | Select[tuple[int]]) -> dict[int, set[TagName]]:
    table = AutoTagBlock.__table__
    rows = session.execute(
        with_owner(
            select(table.c.item_id, Namespace.name, Tag.name, Owner.name)
            .join(Tag, Tag.namespace_id == Namespace.id)
            .join(table, table.c.tag_id == Tag.id)
        ).where(table.c.item_id.in_(item_ids))
    )
    blocks: dict[int, set[TagName]] = {}
    for item_id, namespace, name, owner in rows:
        blocks.setdefault(item_id, set()).add(TagName(namespace, name, owner))

    return blocks


def move_blocks(session: Session, old_tag_id: int, new_tag_id: int) -> None:
    """Before the old tag goes, and its blocks with it; an item blocked from both keeps one block."""
    table = AutoTagBlock.__table__
    session.execute(
        update(table).where(table.c.tag_id == old_tag_id).values(tag_id=new_tag_id).prefix_with("OR IGNORE")
    )


def keep_level(session: Session, old_tag_id: int, new_tag_ids: list[int]) -> None:
    """A renamed rating keeps its place in the order; one merged into another takes that one's."""
    level = session.scalar(select(Tag.level).where(Tag.id == old_tag_id))
    session.execute(update(Tag).where(Tag.id.in_(new_tag_ids), Tag.level.is_(None)).values(level=level))


def delete_implications(session: Session, tag_ids: list[int]) -> None:
    """Of tags about to go, both ways, before their media lose them: else a tag implying one would put it back."""
    table = TagImplication.__table__
    session.execute(delete(table).where(or_(table.c.tag_id.in_(tag_ids), table.c.implied_tag_id.in_(tag_ids))))


def added_times_of(session: Session, tag_id: int) -> dict[int, datetime]:
    links = item_tag.c
    return dict(session.execute(select(links.item_id, links.added_at).where(links.tag_id == tag_id)).all())


def set_added_times(session: Session, times: list[dict[str, object]]) -> None:
    """Rows of link_item_id, link_tag_id and kept_added_at."""
    if times:
        links = item_tag.c
        is_link = and_(links.item_id == bindparam("link_item_id"), links.tag_id == bindparam("link_tag_id"))
        session.execute(update(item_tag).where(is_link).values(added_at=bindparam("kept_added_at")), times)
