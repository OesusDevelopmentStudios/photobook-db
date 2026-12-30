# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from pathlib import Path
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from photobook_db.db._connection import create_sqlite_engine
from photobook_db.db._migrations import upgrade_to_latest_schema
from photobook_db.db.models import Setting

DATABASE_FILE_NAME = "photobook.sqlite3"


class Database:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._session_factory = sessionmaker(engine)

    def session(self) -> Session:
        return self._session_factory()

    def close(self) -> None:
        self.engine.dispose()


class SettingsStore:
    """The settings' values; each setting's owner knows its key, default and rules."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def get(self, key: str) -> Any | None:
        """None if the setting was never changed, so the owner uses its default."""
        with self._database.session() as session:
            setting = session.get(Setting, key)
            return None if setting is None else setting.value

    def set(self, key: str, value: Any) -> None:
        with self._database.session() as session:
            session.merge(Setting(key=key, value=value))
            session.commit()


def lock_for_writing(session: Session) -> None:
    """Before anything is read: no one else changes it between the look and the change."""
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")


def open_database(database_path: Path) -> Database:
    engine = create_sqlite_engine(database_path)
    upgrade_to_latest_schema(engine)
    return Database(engine)
