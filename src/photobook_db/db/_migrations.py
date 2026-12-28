# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine

MIGRATIONS_FOLDER = Path(__file__).parent / "migrations"
# Revisions from before a release, by the release's own one of the same schema: its migrations were made one at release
_RENAMED_REVISIONS = {
    "0006_auto_tag_categories": "0005_release_0_3_3",  # 0.3.3rc1
    "0016_not_duplicate": "0006_release_0_4_0",  # the last development version of 0.4.0
}


def upgrade_to_latest_schema(engine: Engine) -> None:
    migrate(engine, "head")


def migrate(engine: Engine, revision: str, downgrade: bool = False) -> None:
    """Foreign keys are off during a migration, as SQLite's procedure for copying tables asks, and checked after."""
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys = OFF")  # has no effect inside a transaction: first
        connection.commit()
        try:
            with connection.begin():
                _rename_revisions(connection)
                (command.downgrade if downgrade else command.upgrade)(_alembic_config(connection), revision)
                broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise RuntimeError(f"The migration left rows that refer to missing ones: {broken[:5]}")
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            connection.commit()


def _rename_revisions(connection: Connection) -> None:
    """Of a database that a version from before the release made; nothing for a new one, which has no revision yet."""
    if connection.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name = 'alembic_version'").first() is None:
        return

    for old, new in _RENAMED_REVISIONS.items():
        connection.exec_driver_sql("UPDATE alembic_version SET version_num = ? WHERE version_num = ?", (new, old))


def _alembic_config(connection: object) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_FOLDER))
    config.attributes["connection"] = connection  # read by migrations/env.py
    return config
