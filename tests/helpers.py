# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Plain functions and constants that tests in several folders share."""

import io
import json
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from PIL import Image
from sqlalchemy import ColumnElement, Engine, and_, event, insert, select, update
from sqlalchemy.orm import Session

from photobook_db.db import Database
from photobook_db.db.models import MediaItem as MediaModel
from photobook_db.db.models import Album, Author, Category, Namespace, Tag, album_media, item_tag, media_author
from photobook_db.services.access import AccessService
from photobook_db.services.auth import AuthService
from photobook_db.services.tags import TagName, TagsService, stored_shared_name_id
from photobook_db.services.jobs import JobInfo, JobsService, JobStatus
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

PASSWORD = "correct horse battery"
NAMESPACES = frozenset({"category", "author", "character", "rating", "album", "general"})


class DiskFull(Exception):
    """A failure no service handles, as a full disk would cause."""


def user_tags(tags: Iterable[object]) -> list[str]:
    """The tags as text, without those the server gives every file it stores: the meta tags, and the most open rating
    where nobody gave one."""
    return [str(tag) for tag in tags if not str(tag).startswith("meta:") and str(tag) != "rating:public"]


def store_tag(session: Session, text: str, *items: MediaModel) -> None:
    """"category:photo" as the server stores it, for a test that makes its own rows: made if new, and given to these"""
    namespace, name = text.split(":")
    if namespace == "album":
        album = session.scalar(select(Album).where(Album.tag == name))
        album = album or Album(tag=name, name=name, created_at=utc_now())
        session.add(album)
        session.flush()
        for number, item in enumerate(items, start=1):
            session.execute(
                insert(album_media).values(album_id=album.id, media_id=item.media_id, position=1024 * number)
            )
        return

    if namespace in ("author", "category"):
        table = Author if namespace == "author" else Category
        named = session.scalar(select(table).where(table.name == name)) or table(name=name)
        session.add(named)
        session.flush()
        for item in items:
            if namespace == "category":
                item.media.category_id = named.id
            else:
                session.execute(insert(media_author).values(media_id=item.media_id, author_id=named.id))
        return

    namespace_id = session.scalars(select(Namespace.id).where(Namespace.name == namespace)).one()
    of_name = select(Tag).where(Tag.namespace_id == namespace_id, Tag.name == name)
    tag = session.scalar(of_name) or Tag(namespace_id=namespace_id, name=name)
    session.add(tag)
    session.flush()
    for item in items:
        session.execute(insert(item_tag).values(item_id=item.id, tag_id=tag.id))


def album_id(database: Database, tag: str) -> int:
    """One that no album has for a tag that none has"""
    with database.session() as session:
        return session.scalar(select(Album.id).where(Album.tag == tag)) or 999_999


def album_path(client: TestClient, tag: str) -> str:
    return f"/api/v1/albums/{album_id(client.app.state.database, tag)}"


def media_id_of(database: Database, item_id: int) -> int:
    with database.session() as session:
        return session.get_one(MediaModel, item_id).media_id


def shown_ids(media_list: dict[str, list]) -> list[int]:
    """Of the variants a page of GET /media shows, in its order"""
    return [media["shown"]["id"] for media in media_list["items"]]


def album_link(album: str, item_id: int) -> ColumnElement[bool]:
    """The row of album_media with the item's media in the album"""
    return and_(
        album_media.c.album_id == select(Album.id).where(Album.tag == album).scalar_subquery(),
        album_media.c.media_id == select(MediaModel.media_id).where(MediaModel.id == item_id).scalar_subquery(),
    )


def raised_problem(action: Callable[[], object]) -> Problem:
    with pytest.raises(Problem) as raised:
        action()
    return raised.value


@contextmanager
def recorded_queries() -> Iterator[list[str]]:
    """The SQL statements sent to any database meanwhile."""
    statements: list[str] = []

    def record(_connection: object, _cursor: object, statement: str, *_arguments: object) -> None:
        statements.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(Engine, "before_cursor_execute", record)


class UserServices(Protocol):
    """The app's state, or a test's own set of services."""

    auth: AuthService
    access: AccessService
    tags: TagsService


def restrict(services: UserServices, user_id: int, tags: list[str]) -> None:
    """Gives the user these limits in place of any before, as the web admin saves them. "rating:private" stands for the
    highest rating below it."""
    names = [rating.name for rating in services.tags.ratings()]
    places = [names.index(tag.removeprefix("rating:")) for tag in tags if tag.startswith("rating:")]
    max_rating = names[min(places) - 1] if places else None
    others = [tag for tag in tags if not tag.startswith("rating:")]
    services.auth.update_user(user_id, limits=services.access.checked_limits(others, max_rating))


def jpeg_bytes(colour: str = "teal", size: tuple[int, int] = (40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="JPEG")
    return buffer.getvalue()


def upload(
    client: TestClient,
    headers: dict[str, str],
    content: bytes,
    metadata: dict[str, object] | str | None = None,
    file_name: str = "beach.jpg",
    content_type: str = "image/jpeg",
    tags: Iterable[str] = (),
) -> Response:
    """POST /api/v1/media as the app sends it. Without metadata it is called file_name and has those tags; a str is
    sent as it is, e.g. broken JSON. tags: as change_tags() takes them"""
    if metadata is None:
        names = _by_kind(client.app.state.database, tags)
        metadata = {
            "original_filename": file_name,
            "authors": names.authors,
            "category": next(iter(names.categories), None),
            "album_ids": names.album_ids,
            "tags": names.tags,
        }
    metadata_text = metadata if isinstance(metadata, str) else json.dumps(metadata)
    files = {"file": (file_name, content, content_type)}
    return client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata_text})


def upload_jpeg(
    client: TestClient, headers: dict[str, str], colour: str, tags: Iterable[str] = (), name: str | None = None
) -> int:
    """A small JPEG of that colour, stored with those tags, by default as <colour>.jpg; its id."""
    response = upload(client, headers, jpeg_bytes(colour, (8, 8)), file_name=name or f"{colour}.jpg", tags=tags)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def make_video(client: TestClient, media_id: int) -> None:
    """Turns a stored image into a video in the database, for routes only videos have."""
    with client.app.state.database.session() as session:
        video = {"media_kind": "video", "duration_ms": 2000}
        session.execute(update(MediaModel).where(MediaModel.id == media_id).values(**video))
        session.commit()


@dataclass(frozen=True)
class _Names:
    authors: list[str]
    categories: list[str]
    album_ids: list[int]
    tags: list[str]


def _by_kind(database: Database, tags: Iterable[str]) -> _Names:
    """An album there is not is made."""
    given = list(tags)

    def of(namespace: str) -> list[str]:
        return [tag.removeprefix(f"{namespace}:") for tag in given if tag.startswith(f"{namespace}:")]

    with database.session() as session:
        album_ids = [stored_shared_name_id(session, TagName("album", name)) for name in of("album")]
        session.commit()
    shared = ("author:", "category:", "album:")
    return _Names(of("author"), of("category"), album_ids, [tag for tag in given if not tag.startswith(shared)])


def change_tags(
    client: TestClient,
    headers: dict[str, str],
    item_id: int,
    add_tags: Iterable[str] = (),
    remove_tags: Iterable[str] = (),
) -> Response:
    """author:sample_artist, category:photo and album:trip change its media, the others the item. The answer is the
    last request's, or that of the one refused."""
    added, removed = (_by_kind(client.app.state.database, tags) for tags in (add_tags, remove_tags))
    response = None
    of_media = {
        "add_authors": added.authors,
        "remove_authors": removed.authors,
        "add_album_ids": added.album_ids,
        "remove_album_ids": removed.album_ids,
        **({"category": next(iter(added.categories), None)} if added.categories or removed.categories else {}),
    }
    if any(of_media.values()) or removed.categories:
        body = {"media_ids": [media_id_of(client.app.state.database, item_id)], **of_media}
        response = client.post("/api/v1/media/bulk-change", json=body, headers=headers)
        if response.status_code != 200:
            return response

    if added.tags or removed.tags or response is None:
        body = {"item_ids": [item_id], "add_tags": added.tags, "remove_tags": removed.tags}
        response = client.post("/api/v1/items/bulk-tags", json=body, headers=headers)

    return response


def tags_of_item(client: TestClient, item_id: int) -> list[str]:
    """All, with the authors, category and albums of its media, whoever may see them"""
    return [str(tag) for tag in client.app.state.media.get_media(item_id).tags]


def delete_item(client: TestClient, headers: dict[str, str] | None, item_id: int) -> Response:
    """Without its other variants"""
    return client.delete(f"/api/v1/items/{item_id}", headers=headers)


def delete_media(client: TestClient, headers: dict[str, str] | None, *item_ids: int) -> Response:
    """All of the media these are in"""
    return client.post("/api/v1/media/bulk-delete", json=_their_media(client, item_ids), headers=headers)


def link_media(client: TestClient, headers: dict[str, str] | None, *item_ids: int) -> Response:
    """All of the media these are in"""
    return client.post("/api/v1/media/link", json=_their_media(client, item_ids), headers=headers)


def _their_media(client: TestClient, item_ids: Iterable[int]) -> dict[str, list[int]]:
    return {"media_ids": [media_id_of(client.app.state.database, item_id) for item_id in item_ids]}


def wait_for_job(jobs: JobsService, job_id: int) -> JobInfo:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = jobs.get_job(job_id)
        if job.status in (JobStatus.DONE, JobStatus.FAILED):
            return job

        time.sleep(0.01)

    raise AssertionError(f"Job {job_id} did not finish in time")


def wait_until(condition: Callable[[], object], seconds: float, what: str) -> None:
    """Fails rather than hangs: against a hang only, so the time may be generous for a computer busy with other
    tests."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"no {what} within {seconds:.0f} seconds"
        time.sleep(0.01)
