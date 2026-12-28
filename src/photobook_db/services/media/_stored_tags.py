# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tags of media, and the tags the tagger may not give them, in the database. Nothing here commits."""

from datetime import datetime

from sqlalchemy import Select, and_, bindparam, delete, insert, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from photobook_db.db.models import AutoTagBlock, Media, Namespace, Tag, TagImplication, media_tag
from photobook_db.services.media._album_order import new_links
from photobook_db.services.media._tag_rules import TagChange
from photobook_db.services.tags import Owner, TagName, stored_tag_id, with_owner
from photobook_db.utils.time import utc_now


def tags_with_origins_of(
    session: Session, media_ids: list[int] | Select[tuple[int]]
) -> dict[int, list[tuple[TagName, str]]]:
    """A query for the ids avoids SQLite's limit on the number of values in one statement."""
    tag_rows = session.execute(
        with_owner(
            select(media_tag.c.media_id, Namespace.name, Tag.name, Owner.name, media_tag.c.origin)
            .join(Tag, Tag.namespace_id == Namespace.id)
            .join(media_tag, media_tag.c.tag_id == Tag.id)
        )
        .where(media_tag.c.media_id.in_(media_ids))
        .order_by(Namespace.name, Tag.name, Owner.name)  # SQLite sorts NULL first: a tag without owner first
    )
    tags: dict[int, list[tuple[TagName, str]]] = {}
    for media_id, namespace, name, owner, origin in tag_rows:
        tags.setdefault(media_id, []).append((TagName(namespace, name, owner), origin))

    return tags


def tags_of(session: Session, media_ids: list[int] | Select[tuple[int]]) -> dict[int, list[TagName]]:
    return {
        media_id: [tag for tag, _origin in tags] for media_id, tags in tags_with_origins_of(session, media_ids).items()
    }


def tag_ids_of(session: Session, tags: list[TagName]) -> list[int]:
    """Creates the tags that do not exist yet."""
    return [stored_tag_id(session, tag) for tag in dict.fromkeys(tags)]


def save_tag_changes(session: Session, changes: list[TagChange]) -> None:
    """In a few statements for all media, so that renaming a tag on thousands of media stays quick."""
    if not changes:
        return

    tags = list(dict.fromkeys(
        tag for change in changes for tag in [*change.removed, *change.added, *change.marked, *change.blocked]
    ))
    tag_ids = dict(zip(tags, tag_ids_of(session, tags)))
    links = media_tag.c
    is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == bindparam("link_tag_id"))
    removed_links = [
        {"link_media_id": change.media_id, "link_tag_id": tag_ids[tag]} for change in changes for tag in change.removed
    ]
    if removed_links:
        session.execute(delete(media_tag).where(is_link), removed_links)

    added = [(change.media_id, tag_ids[tag]) for change in changes for tag in change.added]
    if added:
        rows = new_links(session, added)
        origins = [origin for change in changes for origin in change.added.values()]
        session.execute(insert(media_tag), [{**row, "origin": origin} for row, origin in zip(rows, origins)])

    marked = [
        {"link_media_id": change.media_id, "link_tag_id": tag_ids[tag], "new_origin": origin}
        for change in changes for tag, origin in change.marked.items()
    ]
    if marked:
        session.execute(update(media_tag).where(is_link).values(origin=bindparam("new_origin")), marked)

    _save_blocks(session, changes, tag_ids)

    # The media table itself, not the Media class: an ORM update would check every loaded Media object.
    media_columns = Media.__table__.c
    session.execute(
        update(Media.__table__).where(media_columns.id == bindparam("changed_id")).values(updated_at=utc_now()),
        [{"changed_id": change.media_id} for change in changes],
    )


def _save_blocks(session: Session, changes: list[TagChange], tag_ids: dict[TagName, int]) -> None:
    table = AutoTagBlock.__table__  # the table itself: the ORM has no bulk delete with parameters
    blocks = [
        {"media_id": change.media_id, "tag_id": tag_ids[tag], "created_at": utc_now()}
        for change in changes for tag in change.blocked
    ]
    if blocks:
        session.execute(sqlite_insert(table).on_conflict_do_nothing(), blocks)

    # Each was added or marked, so its id is known
    unblocked = [
        {"block_media_id": change.media_id, "block_tag_id": tag_ids[tag]}
        for change in changes for tag in change.unblocked
    ]
    if unblocked:
        is_block = and_(table.c.media_id == bindparam("block_media_id"), table.c.tag_id == bindparam("block_tag_id"))
        session.execute(delete(table).where(is_block), unblocked)


def blocks_of(session: Session, media_ids: list[int] | Select[tuple[int]]) -> dict[int, set[TagName]]:
    table = AutoTagBlock.__table__
    rows = session.execute(
        with_owner(
            select(table.c.media_id, Namespace.name, Tag.name, Owner.name)
            .join(Tag, Tag.namespace_id == Namespace.id)
            .join(table, table.c.tag_id == Tag.id)
        ).where(table.c.media_id.in_(media_ids))
    )
    blocks: dict[int, set[TagName]] = {}
    for media_id, namespace, name, owner in rows:
        blocks.setdefault(media_id, set()).add(TagName(namespace, name, owner))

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
    links = media_tag.c
    return dict(session.execute(select(links.media_id, links.added_at).where(links.tag_id == tag_id)).all())


def set_added_times(session: Session, times: list[dict[str, object]]) -> None:
    """Rows of link_media_id, link_tag_id and kept_added_at."""
    if times:
        links = media_tag.c
        is_link = and_(links.media_id == bindparam("link_media_id"), links.tag_id == bindparam("link_tag_id"))
        session.execute(update(media_tag).where(is_link).values(added_at=bindparam("kept_added_at")), times)
