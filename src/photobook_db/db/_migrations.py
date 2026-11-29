# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine

MIGRATIONS_FOLDER = Path(__file__).parent / "migrations"


def upgrade_to_latest_schema(engine: Engine) -> None:
    migrate(engine, "head")


def migrate(engine: Engine, revision: str, downgrade: bool = False) -> None:
    """Foreign keys are off during a migration, as SQLite's procedure for copying tables asks, and checked after."""
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys = OFF")  # has no effect inside a transaction: first
        connection.commit()
        try:
            with connection.begin():
                (command.downgrade if downgrade else command.upgrade)(_alembic_config(connection), revision)
                broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise RuntimeError(f"The migration left rows that refer to missing ones: {broken[:5]}")
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            connection.commit()


def _alembic_config(connection: object) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_FOLDER))
    config.attributes["connection"] = connection  # read by migrations/env.py
    return config
