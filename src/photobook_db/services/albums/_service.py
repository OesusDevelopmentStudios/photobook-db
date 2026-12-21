# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from photobook_db.db import Database
from photobook_db.db.models import ALBUM_NAME_MAX_LENGTH, Album, AlbumNamespace, AlbumTag, Tag, album_tag_link
from photobook_db.services.albums._ratings import album_level
from photobook_db.services.tags import TagName, normalized_tag_name, split_tag
from photobook_db.utils.problems import Problem, validation_error


AUTOMATIC_RATING = ""  # for AlbumsService.change(): that of the album's strictest media


@dataclass(frozen=True)
class AlbumNamespaceInfo:
    name: str
    single_value: bool
    is_builtin: bool
    user_editable: bool  # False: the server alone sets its tags
    allowed_values: tuple[str, ...] | None  # None: any


@dataclass(frozen=True)
class AlbumDetails:
    tag: str  # the name of its album: tag, unique
    name: str  # as people call it; albums may share one
    rating: str | None  # who sees it; None for an album without media or a chosen rating, which everyone sees
    rating_is_chosen: bool  # False: it is that of the album's strictest media, and changes with them
    tags: tuple[TagName, ...]  # its own; sorted by namespace, then name
    created_at: datetime


class AlbumsService:
    """What is said about albums. Which media are in one, and who may see it, is MediaService's and AccessService's."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def namespaces(self) -> list[AlbumNamespaceInfo]:
        """In the order they were added"""
        with self._database.session() as session:
            values: dict[int, list[str]] = {}
            for namespace_id, name in session.execute(
                select(AlbumTag.namespace_id, AlbumTag.name).order_by(AlbumTag.id)
            ):
                values.setdefault(namespace_id, []).append(name)

            return [
                AlbumNamespaceInfo(
                    namespace.name,
                    namespace.single_value,
                    namespace.is_builtin,
                    namespace.user_editable,
                    tuple(values.get(namespace.id, [])) if namespace.fixed_values else None,
                )
                for namespace in session.scalars(select(AlbumNamespace).order_by(AlbumNamespace.id))
            ]

    def details(self, tag: str) -> AlbumDetails:
        """By the name of its album: tag, as typed. Raises 404 not_found, or 422 invalid_tag."""
        with self._database.session() as session:
            return _details(session, _album(session, tag))

    def change(
        self,
        tag: str,
        name: str | None = None,
        rating: str | None = None,
        add_tags: Collection[str] = (),
        remove_tags: Collection[str] = (),
    ) -> AlbumDetails:
        """All or nothing. None keeps the name or the rating; AUTOMATIC_RATING takes a chosen rating off. In a one-tag
        namespace an added tag replaces the album's. Raises 404 not_found, 422 validation_error for the name or the
        rating, or invalid_tag or tag_read_only for a tag."""
        new_name = None if name is None else checked_album_name(name)
        namespaces = {namespace.name: namespace for namespace in self.namespaces()}
        added = [_checked_tag(text, namespaces) for text in add_tags]
        removed = {_parsed(text, namespaces) for text in remove_tags}
        for one in removed:
            _check_editable(one, namespaces)

        with self._database.session() as session:
            album = _album(session, tag)
            if new_name is not None:
                album.name = new_name

            if rating is not None:
                album.rating_id = None if rating == AUTOMATIC_RATING else _rating_id(session, rating)

            tags = [one for one in _tags_of(session, album.id) if one not in removed]
            for one in added:
                if namespaces[one.namespace].single_value:
                    tags = [other for other in tags if other.namespace != one.namespace]
                if one not in tags:
                    tags.append(one)

            session.execute(delete(album_tag_link).where(album_tag_link.c.album_id == album.id))
            if tags:
                links = [{"album_id": album.id, "tag_id": _stored_tag_id(session, one)} for one in tags]
                session.execute(insert(album_tag_link), links)

            session.commit()
            return _details(session, album)


def checked_album_name(name: str) -> str:
    """Any text on one line. Raises 422 validation_error."""
    checked = unicodedata.normalize("NFC", name).strip()
    if not 1 <= len(checked) <= ALBUM_NAME_MAX_LENGTH:
        raise validation_error("body.name", f"1 to {ALBUM_NAME_MAX_LENGTH} characters")

    if any(unicodedata.category(character) == "Cc" for character in checked):
        raise validation_error("body.name", "No line breaks or control characters")

    return checked


def _checked_tag(text: str, namespaces: dict[str, AlbumNamespaceInfo]) -> TagName:
    tag = _parsed(text, namespaces)
    _check_editable(tag, namespaces)
    allowed = namespaces[tag.namespace].allowed_values
    if allowed is not None and tag.name not in allowed:
        raise Problem(422, "invalid_tag", "Invalid tag", f"{tag.namespace} is one of: {', '.join(allowed)}.", tag=text)

    return tag


def _parsed(text: str, namespaces: Collection[str]) -> TagName:
    """As a media tag is read: general without a namespace. Album tags have no owners."""
    namespace, name = split_tag(text, namespaces)
    return TagName(namespace, normalized_tag_name(name))


def _check_editable(tag: TagName, namespaces: dict[str, AlbumNamespaceInfo]) -> None:
    if not namespaces[tag.namespace].user_editable:
        raise Problem(
            422, "tag_read_only", "The server sets this tag", f"Nobody else changes an album's {tag.namespace} tags.",
            tag=str(tag),
        )


def _album(session: Session, tag: str) -> Album:
    album = session.scalars(
        select(Album).join(Tag, Tag.id == Album.tag_id).where(Tag.name == normalized_tag_name(tag))
    ).one_or_none()
    if album is None:
        raise Problem(404, "not_found", "Album not found")

    return album


def _rating_id(session: Session, name: str) -> int:
    ratings = dict(session.execute(select(Tag.name, Tag.id).where(Tag.level.is_not(None)).order_by(Tag.level)).all())
    if name not in ratings:
        raise validation_error("body.rating", f"One of: {', '.join(ratings)}")

    return ratings[name]


def _tags_of(session: Session, album_id: int) -> list[TagName]:
    query = (
        select(AlbumNamespace.name, AlbumTag.name)
        .join(AlbumTag, AlbumTag.namespace_id == AlbumNamespace.id)
        .join(album_tag_link, album_tag_link.c.tag_id == AlbumTag.id)
        .where(album_tag_link.c.album_id == album_id)
        .order_by(AlbumNamespace.name, AlbumTag.name)
    )
    return [TagName(namespace, name) for namespace, name in session.execute(query)]


def _stored_tag_id(session: Session, tag: TagName) -> int:
    """Created if it does not exist yet. Does not commit."""
    namespace_id = session.scalars(select(AlbumNamespace.id).where(AlbumNamespace.name == tag.namespace)).one()
    existing = session.scalar(
        select(AlbumTag.id).where(AlbumTag.namespace_id == namespace_id, AlbumTag.name == tag.name)
    )
    if existing is not None:
        return existing

    new_tag = AlbumTag(namespace_id=namespace_id, name=tag.name)
    session.add(new_tag)
    session.flush()
    return new_tag.id


def _details(session: Session, album: Album) -> AlbumDetails:
    tag = session.scalars(select(Tag.name).where(Tag.id == album.tag_id)).one()
    level = album_level(session, album.tag_id)
    rating = None if level is None else session.scalar(select(Tag.name).where(Tag.level == level))
    tags = tuple(_tags_of(session, album.id))
    return AlbumDetails(tag, album.name, rating, album.rating_id is not None, tags, album.created_at)
