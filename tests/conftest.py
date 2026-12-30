# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Shared test fixtures: every test gets its own data folder, never the user's real one."""

import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import Connection, event, func, select
from sqlalchemy.orm import Mapper, Session

from photobook_db.app import create_app
from photobook_db.config import DEFAULT_HOST, DEFAULT_PORT, Config
from photobook_db.db import DATABASE_FILE_NAME, Database, open_database
from photobook_db.db.models import Media, UserRestriction
from photobook_db.services.auth import AuthService, _passwords

from .helpers import DiskFull


@pytest.fixture(autouse=True)
def no_requests_to_the_internet(monkeypatch: pytest.MonkeyPatch) -> None:
    """The update check asks GitHub; tests give it fake answers instead, and nothing else may go out."""

    def refuse(*_arguments: object, **_options: object) -> None:
        raise AssertionError("a test tried to reach the internet")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@pytest.fixture(autouse=True, scope="session")
def cheap_password_hashing() -> None:
    """Production-strength argon2 takes ~33 ms and 64 MiB per hash; tests only need it to work."""
    _passwords._hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    _passwords._UNKNOWN_USER_HASH = _passwords._hasher.hash("password of a user that does not exist")


@pytest.fixture(autouse=True, scope="session")
def media_ids_unlike_item_ids() -> None:
    """In a new library both would count up from 1, and mistaking one for the other would go unnoticed."""

    @event.listens_for(Media, "before_insert")
    def number(_mapper: Mapper, connection: Connection, media: Media) -> None:
        media.id = max(connection.scalar(select(func.max(Media.id))) or 0, 100_000) + 1


@pytest.fixture
def config(tmp_path: Path) -> Config:
    library_dir = tmp_path / "library"
    library_dir.mkdir()
    return Config(
        host=DEFAULT_HOST,
        port=DEFAULT_PORT,
        data_dir=tmp_path,
        library_dir=library_dir,
        host_machine_id_file=tmp_path / "machine-id",  # none, unless a test writes it: never this computer's
    )


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    """A new database with the current schema, for testing a service on its own."""
    opened_database = open_database(tmp_path / DATABASE_FILE_NAME)
    yield opened_database
    opened_database.close()


@pytest.fixture
def auth(client: TestClient) -> AuthService:
    return client.app.state.auth


@pytest.fixture
def client(config: Config) -> Iterator[TestClient]:
    with TestClient(create_app(config)) as started_client:  # starts the app, which opens the database
        yield started_client


@pytest.fixture
def failing_restriction_writes() -> Iterator[None]:
    """Saving any restricted tag fails, as on a full disk."""

    def fail(session: Session, *_arguments: object) -> None:
        if any(isinstance(row, UserRestriction) for row in session.new):
            raise DiskFull()

    event.listen(Session, "before_flush", fail)
    yield
    event.remove(Session, "before_flush", fail)
