# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from dataclasses import dataclass

from sqlalchemy import Select, delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from photobook_db.db import Database
from photobook_db.db.models import NOT_DELETED, AlbumNamespace, AlbumTag, MediaItem, album_media, album_tag_link
from photobook_db.services.albums._service import AlbumNamespaceInfo, AlbumsService
from photobook_db.services.tags import (
    AUTHOR_NAMESPACE,
    META_NAMESPACE,
    RATING_NAMESPACE,
    TagName,
    TagSort,
    normalized_name_prefix,
    normalized_namespace_name,
    normalized_tag_name,
)
from photobook_db.utils.problems import Problem, validation_error
from photobook_db.utils.time import utc_now


@dataclass(frozen=True)
class AlbumTagUse:
    tag: TagName
    album_count: int  # every album, also empty ones


class AlbumTagAdmin:
    """The albums' namespaces and tags, for the admin. A change applies to every album."""

    def __init__(self, database: Database, albums: AlbumsService) -> None:
        self._database = database
        self._albums = albums

    def namespace(self, name: str) -> AlbumNamespaceInfo:
        """Raises 404 not_found."""
        namespace = next((one for one in self._albums.namespaces() if one.name == name), None)
        if namespace is None:
            raise Problem(404, "not_found", "Namespace not found")

        return namespace

    def create_namespace(self, name: str, single_value: bool) -> None:
        """Raises 409 already_exists or 422 validation_error."""
        name = normalized_namespace_name(name)
        if name == RATING_NAMESPACE:
            raise validation_error("name", "'rating' is taken: an album has a rating of its own")

        if name == AUTHOR_NAMESPACE:
            raise validation_error("name", "'author' is taken: an album has authors of its own")

        with self._database.session() as session:
            session.add(
                AlbumNamespace(
                    name=name,
                    single_value=single_value,
                    is_builtin=False,
                    user_editable=True,
                    fixed_values=False,
                    created_at=utc_now(),
                )
            )
            try:
                session.commit()
            except IntegrityError:
                raise Problem(
                    409, "already_exists", "Namespace exists", f"A namespace {name!r} exists already."
                ) from None

    def check_removable(self, name: str) -> None:
        """Raises 404 not_found or 409 namespace_in_use."""
        if self.namespace(name).is_builtin:
            raise Problem(409, "namespace_in_use", "Namespace is in use", "Built-in namespaces cannot be deleted.")

    def namespace_use(self, name: str) -> tuple[int, int]:
        """How many tags it has, and how many albums have any of them"""
        tags = select(AlbumTag.id).join(AlbumNamespace).where(AlbumNamespace.name == name)
        links = album_tag_link.c
        with self._database.session() as session:
            tag_count = session.scalar(select(func.count()).select_from(tags.subquery())) or 0
            albums = select(func.count(links.album_id.distinct())).where(links.tag_id.in_(tags))
            return tag_count, session.scalar(albums) or 0

    def delete_namespace(self, name: str) -> None:
        """With its tags. Raises as check_removable()."""
        self.check_removable(name)
        with self._database.session() as session:
            session.execute(delete(AlbumNamespace).where(AlbumNamespace.name == name))
            session.commit()

    def tags(self, namespace: str, prefix: str = "", sort: TagSort = TagSort.MOST_USED) -> list[AlbumTagUse]:
        """Those starting with the prefix; equally used ones by name"""
        query = _years() if namespace == META_NAMESPACE else (
            select(AlbumTag.name, func.count(album_tag_link.c.album_id))
            .join(AlbumNamespace)
            .outerjoin(album_tag_link, album_tag_link.c.tag_id == AlbumTag.id)
            .where(AlbumNamespace.name == namespace)
            .group_by(AlbumTag.id)
            .order_by(AlbumTag.name)
        )
        prefix = normalized_name_prefix(prefix)
        with self._database.session() as session:
            found = [
                AlbumTagUse(TagName(namespace, name), count)
                for name, count in session.execute(query)
                if name.startswith(prefix)
            ]

        if sort == TagSort.NAME:
            return found

        return sorted(found, key=lambda one: one.album_count, reverse=sort == TagSort.MOST_USED)

    def album_count(self, tag: TagName) -> int | None:
        """None if there is no such tag."""
        return next((one.album_count for one in self.tags(tag.namespace) if one.tag == tag), None)

    def create_tag(self, namespace: str, name: str) -> TagName:
        """One no album has yet; the only way to a new value of a namespace with fixed ones. Raises 404 not_found,
        409 already_exists, or 422 invalid_tag or namespace_read_only."""
        self._check_may_change(namespace)
        tag = self._typed_tag(namespace, name)
        with self._database.session() as session:
            session.add(AlbumTag(namespace_id=_namespace_id(session, namespace), name=tag.name))
            try:
                session.commit()
            except IntegrityError:
                raise Problem(409, "already_exists", "Tag exists", f"The tag {tag} exists already.") from None

        return tag

    def rename_tag(self, tag: TagName, new_name: str) -> TagName:
        """Within its namespace. Merged into a tag that has the name already. Raises 404 not_found, or 422 invalid_tag
        or namespace_read_only."""
        new_tag = self.checked_new_tag(tag, new_name)
        with self._database.session() as session:
            old_id, new_id = _tag_id(session, tag), _tag_id(session, new_tag)
            if new_tag == tag:
                return tag

            if new_id is None:
                session.get_one(AlbumTag, old_id).name = new_tag.name
            else:
                links = album_tag_link.c
                having_new = select(links.album_id).where(links.tag_id == new_id)
                albums = session.scalars(
                    select(links.album_id).where(links.tag_id == old_id, links.album_id.not_in(having_new))
                ).all()
                if albums:
                    rows = [{"album_id": album_id, "tag_id": new_id} for album_id in albums]
                    session.execute(insert(album_tag_link), rows)

                session.execute(delete(AlbumTag).where(AlbumTag.id == old_id))

            session.commit()

        return new_tag

    def checked_new_tag(self, tag: TagName, new_name: str) -> TagName:
        """What rename_tag() makes of it; raises the same."""
        self._check_exists(tag)
        self._check_may_change(tag.namespace)
        return self._typed_tag(tag.namespace, new_name)

    def delete_tag(self, tag: TagName) -> None:
        """Off every album. Raises 404 not_found or 422 namespace_read_only."""
        self._check_exists(tag)
        self._check_may_change(tag.namespace)
        with self._database.session() as session:
            session.execute(delete(AlbumTag).where(AlbumTag.id == _tag_id(session, tag)))
            session.commit()

    def _typed_tag(self, namespace: str, text: str) -> TagName:
        """A namespace may be typed before the name, but only the tag's own."""
        prefix, separator, name = text.partition(":")
        prefix = prefix.strip().lower()
        if not separator or prefix not in {one.name for one in self._albums.namespaces()}:
            return TagName(namespace, normalized_tag_name(text))

        if prefix != namespace:
            raise Problem(422, "invalid_tag", "Invalid tag", f"Tags here are {namespace} tags.", tag=text)

        return TagName(namespace, normalized_tag_name(name))

    def _check_exists(self, tag: TagName) -> None:
        with self._database.session() as session:
            if _tag_id(session, tag) is None:
                raise Problem(404, "not_found", "Tag not found")

    def _check_may_change(self, namespace: str) -> None:
        if not self.namespace(namespace).user_editable:
            raise Problem(
                422, "namespace_read_only", "The server sets these tags", f"Nobody else changes {namespace} tags."
            )


def _years() -> Select[tuple[str, int]]:
    """The albums' meta tags are not stored: each has the year of its oldest media."""
    links = album_media.c
    oldest = (
        select(func.min(MediaItem.taken_at).label("taken_at"))
        .join(album_media, links.media_id == MediaItem.media_id)
        .where(NOT_DELETED)
        .group_by(links.album_id)
        .subquery()
    )
    year = func.strftime("%Y", oldest.c.taken_at)
    return select(year, func.count()).group_by(year).order_by(year)


def _namespace_id(session: Session, name: str) -> int:
    return session.scalars(select(AlbumNamespace.id).where(AlbumNamespace.name == name)).one()


def _tag_id(session: Session, tag: TagName) -> int | None:
    return session.scalar(
        select(AlbumTag.id).join(AlbumNamespace).where(AlbumNamespace.name == tag.namespace, AlbumTag.name == tag.name)
    )
