# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, delete, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from photobook_db.db import Database
from photobook_db.db.models import ALBUM_NAME_MAX_LENGTH, Album, AlbumNamespace, AlbumTag, Tag, album_tag_link
from photobook_db.services.albums._ratings import album_level, album_levels, media_level
from photobook_db.services.tags import ALBUM_NAMESPACE, TagName, normalized_tag_name, split_tag, stored_tag_id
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

    def all_details(self) -> dict[str, AlbumDetails]:
        """By the name of the album: tag"""
        with self._database.session() as session:
            levels = album_levels(session)
            ratings = _rating_names(session)
            tags: dict[int, list[TagName]] = {}
            for album_id, namespace, name in session.execute(_tag_links()):
                tags.setdefault(album_id, []).append(TagName(namespace, name))

            return {
                tag: _album_details(tag, album, ratings.get(levels[tag]), tags.get(album.id, []))
                for tag, album in session.execute(select(Tag.name, Album).join(Album, Album.tag_id == Tag.id))
            }

    def media_rating(self, tag: str) -> str | None:
        """What the album's rating is without a chosen one. Raises 404 not_found."""
        with self._database.session() as session:
            return _rating_names(session).get(media_level(session, _album(session, tag).tag_id))

    def create(self, tag: str, name: str | None = None, rating: str | None = None, tags: Collection[str] = ()) -> None:
        """Without media: whoever gives one the tag puts it in. The name is made from the tag if None. Raises 409
        album_exists, or as change()."""
        change = self._checked(name, rating, tags, ())
        with self._database.session() as session:
            tag_name = TagName(ALBUM_NAMESPACE, normalized_tag_name(tag))
            if session.scalar(_album_query(tag_name.name)) is not None:
                raise album_exists(tag_name.name)

            try:
                stored_tag_id(session, tag_name)
            except IntegrityError:  # made meanwhile
                raise album_exists(tag_name.name) from None

            self._apply(session, _album(session, tag), change)
            session.commit()

    def check_change(self, name: str | None, add_tags: Collection[str], remove_tags: Collection[str]) -> None:
        """Raises what change() would for them."""
        self._checked(name, None, add_tags, remove_tags)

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
        self._change([tag], self._checked(name, rating, add_tags, remove_tags))
        return self.details(tag)

    def change_many(
        self,
        tags: Collection[str],
        rating: str | None = None,
        add_tags: Collection[str] = (),
        remove_tags: Collection[str] = (),
    ) -> None:
        """As change(): if one of the albums cannot be changed, none is."""
        self._change(tags, self._checked(None, rating, add_tags, remove_tags))

    def _change(self, tags: Collection[str], change: "_Change") -> None:
        with self._database.session() as session:
            for tag in tags:
                self._apply(session, _album(session, tag), change)
            session.commit()

    def _checked(
        self, name: str | None, rating: str | None, add_tags: Collection[str], remove_tags: Collection[str]
    ) -> "_Change":
        namespaces = {namespace.name: namespace for namespace in self.namespaces()}
        removed = {_parsed(text, namespaces) for text in remove_tags}
        for tag in removed:
            _check_editable(tag, namespaces)

        return _Change(
            None if name is None else checked_album_name(name),
            rating,
            [_checked_tag(text, namespaces) for text in add_tags],
            removed,
            {namespace.name for namespace in namespaces.values() if namespace.single_value},
        )

    @staticmethod
    def _apply(session: Session, album: Album, change: "_Change") -> None:
        """Does not commit."""
        if change.name is not None:
            album.name = change.name

        if change.rating is not None:
            album.rating_id = None if change.rating == AUTOMATIC_RATING else _rating_id(session, change.rating)

        tags = [tag for tag in _tags_of(session, album.id) if tag not in change.removed]
        for tag in change.added:
            if tag.namespace in change.one_tag_namespaces:
                tags = [other for other in tags if other.namespace != tag.namespace]
            if tag not in tags:
                tags.append(tag)

        session.execute(delete(album_tag_link).where(album_tag_link.c.album_id == album.id))
        if tags:
            links = [{"album_id": album.id, "tag_id": _stored_tag_id(session, tag)} for tag in tags]
            session.execute(insert(album_tag_link), links)


@dataclass(frozen=True)
class _Change:
    """Checked, except for the rating"""

    name: str | None
    rating: str | None
    added: list[TagName]
    removed: set[TagName]
    one_tag_namespaces: set[str]


def album_exists(tag_name: str) -> Problem:
    return Problem(
        409, "album_exists", "Album exists", f"An album has the tag {tag_name} already; choose another.", tag=tag_name
    )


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
    album = session.scalar(_album_query(normalized_tag_name(tag)))
    if album is None:
        raise Problem(404, "not_found", "Album not found")

    return album


def _album_query(tag_name: str) -> Select[tuple[Album]]:
    return select(Album).join(Tag, Tag.id == Album.tag_id).where(Tag.name == tag_name)


def _rating_names(session: Session) -> dict[int | None, str]:
    """By level"""
    return dict(session.execute(select(Tag.level, Tag.name).where(Tag.level.is_not(None))).all())


def _rating_id(session: Session, name: str) -> int:
    ratings = dict(session.execute(select(Tag.name, Tag.id).where(Tag.level.is_not(None)).order_by(Tag.level)).all())
    if name not in ratings:
        raise validation_error("body.rating", f"One of: {', '.join(ratings)}")

    return ratings[name]


def _tags_of(session: Session, album_id: int) -> list[TagName]:
    query = _tag_links().where(album_tag_link.c.album_id == album_id)
    return [TagName(namespace, name) for _album_id, namespace, name in session.execute(query)]


def _tag_links() -> Select[tuple[int, str, str]]:
    """Each album's id with the namespace and the name of one of its tags; sorted by these"""
    return (
        select(album_tag_link.c.album_id, AlbumNamespace.name, AlbumTag.name)
        .join(AlbumTag, album_tag_link.c.tag_id == AlbumTag.id)
        .join(AlbumNamespace, AlbumTag.namespace_id == AlbumNamespace.id)
        .order_by(AlbumNamespace.name, AlbumTag.name)
    )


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
    rating = _rating_names(session).get(album_level(session, album.tag_id))
    return _album_details(tag, album, rating, _tags_of(session, album.id))


def _album_details(tag: str, album: Album, rating: str | None, tags: list[TagName]) -> AlbumDetails:
    return AlbumDetails(tag, album.name, rating, album.rating_id is not None, tuple(tags), album.created_at)
