# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import json
import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.exc import IntegrityError

from photobook_db.db import DATABASE_FILE_NAME, Database, open_database
from photobook_db.db._connection import create_sqlite_engine
from photobook_db.db._migrations import migrate as migrate_database
from photobook_db.db.models import Base, Media, MediaItem, Namespace, Tag, item_tag

from ..helpers import store_tag


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / DATABASE_FILE_NAME


@pytest.fixture
def database(database_path: Path) -> Iterator[Database]:
    opened_database = open_database(database_path)
    yield opened_database
    opened_database.close()


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def add_media_with_tag(database: Database) -> int:
    with database.session() as session:
        general = session.scalars(select(Namespace).where(Namespace.name == "general")).one()
        tag = Tag(namespace_id=general.id, name="summer")
        image = MediaItem(
            media=Media(),
            sha256="ab" * 32,
            storage_path="photo/_unknown/2024/beach_abababab.jpg",
            original_filename="beach.jpg",
            mime_type="image/jpeg",
            width=40,
            height=30,
            file_size=1234,
            taken_at=now(),
            taken_at_source="import_time",
            imported_at=now(),
            updated_at=now(),
        )
        session.add_all([tag, image])
        session.flush()
        session.execute(item_tag.insert().values(item_id=image.id, tag_id=tag.id))
        session.commit()
        return image.id


def test_creates_tables_in_empty_database(database: Database) -> None:
    table_names = set(inspect(database.engine).get_table_names())

    assert {"namespace", "tag", "media_item", "item_tag"} <= table_names


def test_adds_builtin_namespaces(database: Database) -> None:
    with database.session() as session:
        namespaces = {namespace.name: namespace for namespace in session.scalars(select(Namespace))}

    assert set(namespaces) == {"category", "author", "character", "rating", "album", "general", "meta", "copyright"}
    assert all(namespace.is_builtin for namespace in namespaces.values())
    assert {name for name, namespace in namespaces.items() if not namespace.user_editable} == {"meta"}
    single_value_names = {name for name, namespace in namespaces.items() if namespace.single_value}
    assert single_value_names == {"category", "rating"}


def test_uses_write_ahead_log_and_foreign_keys(database: Database) -> None:
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_opening_again_keeps_data(database_path: Path) -> None:
    first_opening = open_database(database_path)
    add_media_with_tag(first_opening)
    first_opening.close()

    second_opening = open_database(database_path)
    with second_opening.session() as session:
        image_count = len(session.scalars(select(MediaItem)).all())
        namespace_count = len(session.scalars(select(Namespace)).all())
    second_opening.close()

    assert image_count == 1
    assert namespace_count == 8  # the built-in namespaces are not added twice


# Alembic cannot compare it: test_a_tag_is_unique_by_name_and_owner checks it instead.
@pytest.mark.filterwarnings("ignore:.*expression-based index '?ix_tag_namespace_id_name_owner_id")
def test_models_match_migrations(database: Database) -> None:
    with database.engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)

    assert differences == [], "The models differ from the migrations; add a migration for the change."


def test_migrations_can_be_undone_and_redone(database: Database) -> None:
    migrate_database(database.engine, "base", downgrade=True)
    assert "media_item" not in inspect(database.engine).get_table_names()

    migrate_database(database.engine, "head")
    assert "media_item" in inspect(database.engine).get_table_names()


def test_deleting_media_removes_its_tag_links(database: Database) -> None:
    media_id = add_media_with_tag(database)

    with database.session() as session:
        session.execute(delete(MediaItem).where(MediaItem.id == media_id))
        session.commit()
        remaining_links = session.execute(select(item_tag)).all()

    assert remaining_links == []


def test_tag_names_are_unique_within_a_namespace(database: Database) -> None:
    with database.session() as session:
        general = session.scalars(select(Namespace).where(Namespace.name == "general")).one()
        session.add_all([Tag(namespace_id=general.id, name="summer"), Tag(namespace_id=general.id, name="summer")])

        with pytest.raises(IntegrityError):
            session.commit()


def test_a_tag_is_unique_by_name_and_owner(database: Database) -> None:
    with database.session() as session:
        namespace_rows = session.execute(select(Namespace.name, Namespace.id))
        namespace_ids = {name: namespace_id for name, namespace_id in namespace_rows}
        owners = [Tag(namespace_id=namespace_ids["copyright"], name=name) for name in ("studio_a", "studio_b")]
        session.add_all(owners)
        session.flush()
        character = namespace_ids["character"]
        session.add_all([Tag(namespace_id=character, name="hero", owner_id=owner.id) for owner in owners])
        session.add(Tag(namespace_id=character, name="hero"))
        session.commit()  # three tags: each owner's and one without

        session.add(Tag(namespace_id=character, name="hero", owner_id=owners[0].id))
        with pytest.raises(IntegrityError):
            session.commit()


def test_takes_videos_with_their_own_date(database: Database) -> None:
    media_id = add_media_with_tag(database)
    with database.session() as session:
        video = session.get(MediaItem, media_id)
        video.media_kind = "video"
        video.taken_at_source = "container"
        video.duration_ms = 222400
        video.frame_rate = 29.97
        session.commit()

    with database.session() as session:
        stored = session.get(MediaItem, media_id)
        assert (stored.media_kind, stored.taken_at_source, stored.frame_rate) == ("video", "container", 29.97)


def test_refuses_an_unknown_kind(database: Database) -> None:
    media_id = add_media_with_tag(database)
    with database.session() as session, pytest.raises(IntegrityError):
        session.get(MediaItem, media_id).media_kind = "sound"
        session.commit()


def rows(database_path: Path, query: str) -> list[tuple[object, ...]]:
    engine = create_sqlite_engine(database_path)
    with engine.connect() as connection:
        found = [tuple(row) for row in connection.execute(text(query))]
    engine.dispose()
    return found


def execute(database_path: Path, *statements: str) -> None:
    engine = create_sqlite_engine(database_path)
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))
    engine.dispose()


def schema(database_path: Path) -> list[tuple[str, str, str]]:
    """(type, name, SQL) of every table and index."""
    return [(kind, name, sql or "") for kind, name, sql in rows(  # type: ignore[misc]
        database_path, "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
    )]


def test_no_name_in_the_schema_says_image(database: Database, database_path: Path) -> None:
    """Only the media kind 'image' itself: every table, column, index and constraint says media."""
    for _kind, name, sql in schema(database_path):
        without_values = re.sub(r"'[^']*'", "''", sql)
        assert "image" not in name and "image" not in without_values, sql


def test_constraints_are_named_as_the_models_name_them(database: Database, database_path: Path) -> None:
    [item_sql] = [sql for kind, name, sql in schema(database_path) if name == "media_item"]

    assert "CONSTRAINT ck_media_item_taken_at_source CHECK" in item_sql
    assert "CONSTRAINT ck_media_item_media_kind CHECK" in item_sql
    [link_sql] = [sql for kind, name, sql in schema(database_path) if name == "item_tag"]
    assert "CONSTRAINT ck_item_tag_origin CHECK" in link_sql


def add_block(database_path: Path, media_id: int, item_column: str = "item_id") -> None:
    """The tagger never gives the item its tag summer again. item_column: media_id up to 0.4.0"""
    execute(database_path, f"INSERT INTO auto_tag_block ({item_column}, tag_id, created_at) "
                           f"SELECT {media_id}, id, '2026-12-18 10:00:00' FROM tag WHERE name = 'summer'")


def test_deleting_media_removes_what_refers_to_it(database: Database, database_path: Path) -> None:
    media_id = add_media_with_tag(database)
    execute(database_path, "INSERT INTO file_move (item_id, from_path, to_path, created_at) "
                           f"VALUES ({media_id}, 'a.jpg', 'b.jpg', '2025-01-01 00:00:00')")
    add_block(database_path, media_id)

    with database.session() as session:
        session.execute(delete(MediaItem).where(MediaItem.id == media_id))
        session.commit()

    assert rows(database_path, "SELECT COUNT(*) FROM item_tag") == [(0,)]
    assert rows(database_path, "SELECT COUNT(*) FROM file_move") == [(0,)]
    assert rows(database_path, "SELECT COUNT(*) FROM auto_tag_block") == [(0,)]


def test_deleting_a_tag_removes_its_blocks(database: Database, database_path: Path) -> None:
    media_id = add_media_with_tag(database)
    add_block(database_path, media_id)

    execute(database_path, "DELETE FROM item_tag", "DELETE FROM tag WHERE name = 'summer'")

    assert rows(database_path, "SELECT COUNT(*) FROM auto_tag_block") == [(0,)]


def test_a_tag_of_an_item_is_a_humans_unless_told_otherwise(database: Database, database_path: Path) -> None:
    add_media_with_tag(database)

    assert rows(database_path, "SELECT origin FROM item_tag") == [("user",)]


def test_refuses_an_unknown_origin(database: Database) -> None:
    add_media_with_tag(database)

    with pytest.raises(IntegrityError), database.engine.begin() as connection:
        connection.execute(text("UPDATE item_tag SET origin = 'robot'"))


def test_without_stored_ratings_the_defaults_become_tags(database_path: Path) -> None:
    open_database(database_path).close()

    assert tag_names(database_path, "rating") == ["public", "private"]


RELEASE_0_1_0 = "0001"
RELEASE_0_2_0 = "0002_release_0_2_0"


def migrate(database_path: Path, revision: str, downgrade: bool = False) -> None:
    """As the server migrates: on its connection, foreign keys off meanwhile. Unlike open_database(), it can stop
    before the latest revision, so that a test can add rows as they were then."""
    engine = create_sqlite_engine(database_path)
    try:
        migrate_database(engine, revision, downgrade)
    finally:
        engine.dispose()  # also when a test expects the migration to fail


def tag_names(database_path: Path, namespace: str) -> list[str]:
    return [name for (name,) in rows(database_path, (
        "SELECT tag.name FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
        f"WHERE namespace.name = '{namespace}' ORDER BY tag.id"
    ))]


def add_0_1_0_rows(database_path: Path) -> None:
    """What a 0.1.0 server holds: a user, a namespace of its own, two photos with tags (a category and a rating
    among them, which were tags only once a photo had them), a file move, the ratings the settings allowed, an image
    upload limit, a queued relayout of one photo and a finished one that failed for the other."""
    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at) "
        "VALUES (5, 'sample_user', 'x', 'user', '2024-05-01 09:00:00')",
        "INSERT INTO namespace (id, name, single_value, is_builtin, created_at) "
        "VALUES (20, 'weather', 0, 0, '2024-05-01 09:00:00')",
        "INSERT INTO tag (id, namespace_id, name) SELECT 30, id, 'summer' FROM namespace WHERE name = 'general'",
        "INSERT INTO tag (id, namespace_id, name) SELECT 31, id, 'refs' FROM namespace WHERE name = 'category'",
        "INSERT INTO tag (id, namespace_id, name) SELECT 32, id, 'public' FROM namespace WHERE name = 'rating'",
        "INSERT INTO tag (id, namespace_id, name) VALUES (33, 20, 'sunny')",
        "INSERT INTO image (id, sha256, storage_path, original_filename, mime_type, width, height, file_size, "
        "taken_at, taken_at_source, taken_at_utc_offset_minutes, imported_at, updated_at, imported_by_user_id, "
        f"revision) VALUES (3, '{'ab' * 32}', 'photo/beach.jpg', 'beach.jpg', 'image/jpeg', 40, 30, 1234, "
        "'2024-05-01 10:00:00', 'exif', 120, '2024-05-02 10:00:00', '2024-05-03 10:00:00', 5, 2), "
        f"(8, '{'cd' * 32}', 'photo/dunes.png', 'dunes.png', 'image/png', 640, 480, 98765, '2024-06-01 10:00:00', "
        "'file_mtime', NULL, '2024-06-02 11:00:00', '2024-06-02 11:00:00', NULL, 0)",
        "INSERT INTO image_tag (image_id, tag_id) VALUES (3, 30), (3, 31), (3, 32), (8, 30), (8, 33)",
        "INSERT INTO file_move (id, image_id, from_path, to_path, created_at) "
        "VALUES (4, 8, 'dunes.png', 'photo/dunes.png', '2025-01-01 00:00:00')",
        "INSERT INTO setting (key, value) VALUES ('rating_values', '[\"public\", \"members_only\"]'), "
        "('max_upload_bytes', '104857600')",
        "INSERT INTO job (id, kind, status, params, progress_done, result, created_at) VALUES "
        "(1, 'relayout', 'queued', '{\"image_ids\": [3]}', 0, NULL, '2025-01-01 00:00:00'), "
        "(2, 'relayout', 'done', '{}', 2, '{\"moved\": 1, \"unchanged\": 0, \"failed\": [{\"image_id\": 8, "
        "\"code\": \"move_failed\"}]}', '2025-01-01 00:00:00')",
    )


MEDIA_ROWS = "SELECT * FROM {table} ORDER BY id"
LINK_ROWS = "SELECT {table}_id, tag_id FROM {table}_tag ORDER BY {table}_id, tag_id"
MOVE_ROWS = "SELECT id, {table}_id, from_path, to_path, created_at FROM file_move"
NAMESPACE_ROWS = "SELECT id, name, single_value, is_builtin FROM namespace ORDER BY id"
TAG_ROWS = "SELECT id, namespace_id, name FROM tag ORDER BY id"
SETTING_ROWS = "SELECT key, value FROM setting ORDER BY key"
JOB_ROWS = "SELECT id, params, result FROM job ORDER BY id"


def table_rows(database_path: Path, table: str) -> list[list[tuple[object, ...]]]:
    return [rows(database_path, query.format(table=table)) for query in (MEDIA_ROWS, LINK_ROWS, MOVE_ROWS)]


def comparable(found: list[tuple[str, str, str]]) -> list[tuple[str, str, list[str]]]:
    """Without what SQLite writes differently for the same schema: a renamed table's quotes, the constraints' order."""
    return [
        (kind, name, sorted(line.strip() for line in sql.replace('"', "").replace(",", "").split("\n")))
        for kind, name, sql in found
    ]


def test_upgrade_from_0_1_0_keeps_every_row_under_the_new_names(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_1_0)
    add_0_1_0_rows(database_path)
    images, links, moves = table_rows(database_path, "image")

    migrate(database_path, RELEASE_0_2_0)

    no_video = ("image", None, None, None, None, None)
    assert rows(database_path, MEDIA_ROWS.format(table="media")) == [image + no_video for image in images]
    assert rows(database_path, LINK_ROWS.format(table="media")) == links
    assert rows(database_path, MOVE_ROWS.format(table="media")) == moves
    # A link from before is dated by its medium's import, the only date known for it.
    assert set(rows(database_path, "SELECT media_id, added_at FROM media_tag")) == {
        (3, "2024-05-02 10:00:00"), (8, "2024-06-02 11:00:00")
    }
    tables = {name for kind, name, _sql in schema(database_path) if kind == "table"}
    assert {"media", "media_tag", "file_move"} <= tables and not {"image", "image_tag"} & tables
    jobs = [(job_id, json.loads(params), json.loads(result or "null")) for job_id, params, result in rows(
        database_path, JOB_ROWS
    )]
    assert jobs == [
        (1, {"media_ids": [3]}, None),
        (2, {}, {"moved": 1, "unchanged": 0, "failed": [{"media_id": 8, "code": "move_failed"}]}),
    ]


def test_upgrade_from_0_1_0_adds_meta_and_the_fixed_values(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_1_0)
    add_0_1_0_rows(database_path)

    migrate(database_path, RELEASE_0_2_0)

    namespaces = rows(database_path, "SELECT name, user_editable, fixed_values FROM namespace ORDER BY id")
    assert namespaces == [
        ("category", 1, 1), ("author", 1, 0), ("character", 1, 0), ("rating", 1, 1), ("album", 1, 0),
        ("general", 1, 0), ("weather", 1, 0), ("meta", 0, 0),
    ]
    # The ratings the settings allowed, in their order, and the categories in use with the two new ones
    assert tag_names(database_path, "rating") == ["public", "members_only"]
    assert tag_names(database_path, "category") == ["refs", "photo", "artwork"]
    assert rows(database_path, SETTING_ROWS) == [("max_image_upload_bytes", 104857600)]


def test_undoing_0_2_0_gives_back_the_0_1_0_database(database_path: Path, tmp_path: Path) -> None:
    migrate(database_path, RELEASE_0_1_0)
    add_0_1_0_rows(database_path)
    before = [table_rows(database_path, "image")] + [
        rows(database_path, query) for query in (NAMESPACE_ROWS, TAG_ROWS, SETTING_ROWS, JOB_ROWS)
    ]
    migrate(database_path, RELEASE_0_2_0)

    migrate(database_path, RELEASE_0_1_0, downgrade=True)

    after = [table_rows(database_path, "image")] + [
        rows(database_path, query) for query in (NAMESPACE_ROWS, TAG_ROWS, SETTING_ROWS, JOB_ROWS)
    ]
    assert after == before
    # The same tables, indexes and constraints as 0.1.0 made
    fresh_0_1_0 = tmp_path / "fresh.sqlite3"
    migrate(fresh_0_1_0, RELEASE_0_1_0)
    assert comparable(schema(database_path)) == comparable(schema(fresh_0_1_0))


def test_undoing_0_2_0_drops_meta_and_the_values_no_photo_has(database: Database, database_path: Path) -> None:
    media_id = add_media_with_tag(database)  # general:summer
    with database.session() as session:
        for tag in ("rating:public", "category:photo", "meta:hi_res"):
            store_tag(session, tag, session.get_one(MediaItem, media_id))
        session.commit()
    database.close()

    migrate(database_path, RELEASE_0_1_0, downgrade=True)

    assert rows(database_path, (
        "SELECT namespace.name || ':' || tag.name FROM image_tag JOIN tag ON tag.id = image_tag.tag_id "
        "JOIN namespace ON namespace.id = tag.namespace_id ORDER BY tag.id"
    )) == [("rating:public",), ("general:summer",), ("category:photo",)]
    assert "meta" not in {name for (name,) in rows(database_path, "SELECT name FROM namespace")}
    assert tag_names(database_path, "rating") == ["public"]  # private was a value only
    assert tag_names(database_path, "category") == ["photo"]  # so was artwork
    assert rows(database_path, SETTING_ROWS) == [("rating_values", '["public", "private"]')]


# The schema of 0.1.0 cannot hold a video; going back must not lose one quietly.
def test_undoing_0_2_0_refuses_while_videos_are_stored(database: Database, database_path: Path) -> None:
    media_id = add_media_with_tag(database)
    with database.session() as session:
        session.get(MediaItem, media_id).media_kind = "video"
        session.commit()
    database.close()

    with pytest.raises(RuntimeError, match="videos are stored"):
        migrate(database_path, RELEASE_0_1_0, downgrade=True)

    assert rows(database_path, "SELECT COUNT(*) FROM media_item") == [(1,)]


RELEASE_0_3_0 = "0003_release_0_3_0"
USER_ROWS = "SELECT id, username, password_hash, role, created_at FROM user ORDER BY id"
MEDIA_0_2_0_ROWS = (
    "SELECT id, sha256, storage_path, original_filename, mime_type, width, height, file_size, taken_at, "
    "taken_at_source, imported_at, updated_at, imported_by_user_id, revision, media_kind FROM media ORDER BY id"
)
LINK_0_2_0_ROWS = "SELECT media_id, tag_id, added_at FROM media_tag ORDER BY tag_id, media_id"
JOB_KINDS = "SELECT id, kind, status FROM job ORDER BY id"


def add_0_2_0_rows(database_path: Path, folder_imports: bool = True) -> None:
    """Two users, four photos, an album and a general tag on some of them, and jobs, as 0.2.0 stored them."""
    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at) "
        "VALUES (5, 'sample_user', 'x', 'user', '2024-05-01 09:00:00'), "
        "(6, 'admin_user', 'y', 'admin', '2024-05-01 09:00:00')",
        "INSERT INTO media (id, sha256, storage_path, original_filename, mime_type, width, height, file_size, "
        "taken_at, taken_at_source, imported_at, updated_at, imported_by_user_id, revision, media_kind) VALUES "
        + ", ".join(
            f"({media_id}, '{media_id:064x}', 'photo/{name}', '{name}', 'image/jpeg', 4, 3, 10, '2024-05-01 10:00:00', "
            "'exif', '2024-05-02 10:00:00', '2024-05-02 10:00:00', 5, 0, 'image')"
            for media_id, name in ((1, "lake.jpg"), (2, "hills.jpg"), (3, "beach.jpg"), (4, "city.jpg"))
        ),
        "INSERT INTO tag (id, namespace_id, name) SELECT 40, id, 'trip' FROM namespace WHERE name = 'album'",
        "INSERT INTO tag (id, namespace_id, name) SELECT 41, id, 'summer' FROM namespace WHERE name = 'general'",
        "INSERT INTO media_tag (media_id, tag_id, added_at) VALUES "
        "(1, 40, '2025-02-01 00:00:00'), (2, 40, '2025-01-01 00:00:00'), (3, 40, '2025-02-01 00:00:00'), "
        "(1, 41, '2025-03-01 00:00:00'), (4, 41, '2025-03-01 00:00:00')",
        "INSERT INTO job (id, kind, status, params, progress_done, created_at) VALUES "
        "(2, 'relayout', 'done', '{}', 0, '2026-11-02 10:00:00')"
        + (
            ", (1, 'folder_import', 'done', '{\"source_subdir\": \"trip\"}', 3, '2026-11-01 10:00:00'), "
            "(3, 'folder_import', 'queued', '{\"source_subdir\": \"\"}', 0, '2026-11-03 10:00:00')"
            if folder_imports else ""
        ),
    )


def test_upgrade_from_0_2_0_keeps_every_row(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_2_0)
    add_0_2_0_rows(database_path)
    before = [rows(database_path, query) for query in (USER_ROWS, MEDIA_0_2_0_ROWS, LINK_0_2_0_ROWS, TAG_ROWS)]

    migrate(database_path, RELEASE_0_3_0)

    assert [rows(database_path, query) for query in (USER_ROWS, MEDIA_0_2_0_ROWS, LINK_0_2_0_ROWS, TAG_ROWS)] == before
    # Nobody may delete at first, and nothing is deleted
    assert rows(database_path, "SELECT id, may_delete_media FROM user ORDER BY id") == [(5, 0), (6, 0)]
    assert rows(database_path, "SELECT DISTINCT deletion_id FROM media") == [(None,)]
    assert rows(database_path, "SELECT COUNT(*) FROM deletion") == [(0,)]
    # An album keeps 0.2's order: when each item was added, then its file name. Other tags get no position.
    assert rows(database_path, "SELECT media_id, position FROM media_tag WHERE tag_id = 40 ORDER BY position") == [
        (2, 1024), (3, 2048), (1, 3072)  # hills first; then beach and lake, added at the same moment, by name
    ]
    assert rows(database_path, "SELECT position FROM media_tag WHERE tag_id = 41") == [(None,), (None,)]
    # Folder imports are gone with their jobs; the others stay
    assert rows(database_path, JOB_KINDS) == [(2, "relayout", "done")]
    assert rows(database_path, "SELECT COUNT(*) FROM import_failure") == [(0,)]


def test_upgrade_to_0_3_0_blocks_the_tags_each_restriction_named(
    database_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Never more visible than before: exceptions and dates are dropped, every other tag is blocked on its own."""
    migrate(database_path, RELEASE_0_2_0)
    add_0_2_0_rows(database_path)
    terms = ["rating:private,-album:shared", "rating:(private|restricted)", "Beach", "character:*", "year:2020"]
    execute(database_path, *(f"INSERT INTO user_restriction (user_id, term) VALUES (5, '{term}')" for term in terms))

    with caplog.at_level(logging.WARNING):
        migrate(database_path, RELEASE_0_3_0)

    assert rows(database_path, "SELECT term FROM user_restriction WHERE user_id = 5 ORDER BY term") == [
        ("character:*",), ("general:beach",), ("rating:private",), ("rating:restricted",)
    ]
    assert "'year:2020' of sample_user" in caplog.text


def test_undoing_0_3_0_gives_back_the_0_2_0_database(database_path: Path, tmp_path: Path) -> None:
    """Deleted media come back: without the column, nothing says they were deleted."""
    migrate(database_path, RELEASE_0_2_0)
    add_0_2_0_rows(database_path, folder_imports=False)  # those cannot come back
    queries = (USER_ROWS, MEDIA_0_2_0_ROWS, LINK_0_2_0_ROWS, TAG_ROWS, JOB_KINDS)
    before = [rows(database_path, query) for query in queries]
    migrate(database_path, RELEASE_0_3_0)
    execute(
        database_path,
        "UPDATE user SET may_delete_media = 1 WHERE id = 5",
        "INSERT INTO deletion (id, user_id, created_at) VALUES (1, 5, '2026-12-01 10:00:00')",
        "UPDATE media SET deletion_id = 1 WHERE id = 4",
        "UPDATE media_tag SET position = 512 WHERE media_id = 1 AND tag_id = 40",
        "INSERT INTO import_failure (user_id, file_name, code, title, detail, created_at) "
        "VALUES (5, 'notes.jpg', 'unsupported_media_type', 'Not a supported image', NULL, '2026-12-04 10:00:00')",
    )

    migrate(database_path, RELEASE_0_2_0, downgrade=True)

    assert [rows(database_path, query) for query in queries] == before
    # The same tables, indexes and constraints as 0.2.0 made
    fresh_0_2_0 = tmp_path / "fresh.sqlite3"
    migrate(fresh_0_2_0, RELEASE_0_2_0)
    assert comparable(schema(database_path)) == comparable(schema(fresh_0_2_0))


RELEASE_0_3_2 = "0004_release_0_3_2"
# Without the fixed values of rating and category
OWNED_TAG_ROWS = (
    "SELECT namespace.name, tag.name, owner.name FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
    "LEFT JOIN tag AS owner ON owner.id = tag.owner_id WHERE namespace.fixed_values = 0 "
    "ORDER BY namespace.name, tag.name"
)


def add_tags_with_at_signs(database_path: Path) -> None:
    """On the 0.2.0 rows at 0.3.0: tags with '@' of every kind, an album named like another once its '@' goes, an
    admin's own namespace called copyright, and restrictions and hidden filters naming such tags."""
    tag = "INSERT INTO tag (id, namespace_id, name) SELECT {id}, id, '{name}' FROM namespace WHERE name = '{namespace}'"
    execute(
        database_path,
        "INSERT INTO namespace (id, name, single_value, is_builtin, user_editable, fixed_values, created_at) "
        "VALUES (30, 'copyright', 0, 0, 1, 0, '2025-01-01 00:00:00')",
        *(tag.format(id=tag_id, namespace=namespace, name=name) for tag_id, namespace, name in (
            (50, "character", "hero@sample_studio"),  # becomes hero, owned by sample_studio
            (51, "general", "kid@sample_studio"),  # the same owner
            (52, "general", "a@b@c"),  # two: no owner
            (53, "general", "ends_with@"),  # no owner's name
            (54, "album", "trip@home"),  # albums have no owners, and trip_home exists
            (55, "album", "trip_home"),
            (56, "copyright", "old_owner"),
        )),
        "INSERT INTO media_tag (media_id, tag_id, added_at, position) VALUES "
        "(1, 50, '2025-04-01 00:00:00', NULL), (1, 51, '2025-04-02 00:00:00', NULL), "
        "(2, 51, '2025-04-03 00:00:00', NULL), "
        "(3, 52, '2025-04-01 00:00:00', NULL), (4, 56, '2025-04-01 00:00:00', NULL), "
        "(1, 54, '2025-04-01 00:00:00', 1024), (2, 54, '2025-04-01 00:00:00', 2048), "
        "(2, 55, '2025-04-01 00:00:00', 1024), (3, 55, '2025-04-01 00:00:00', 2048)",
        "INSERT INTO user_restriction (user_id, term) VALUES "
        "(5, 'character:hero@sample_studio'), (5, 'album:trip@home'), (5, 'album:trip@*'), "
        "(5, 'character:villain@sample_studio'), (5, 'rating:private')",
        "INSERT INTO user_pref (user_id, hidden_filters) VALUES "
        "(5, '[\"kid@sample_studio\", \"a@b@c\", \"general:kid@sample_studio|-album:trip@home\", "
        "\"rating:(private|x@y@z)\"]')",
    )


def test_upgrade_from_0_3_1_keeps_every_row(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_3_0)  # 0.3.1 changed nothing in the database
    add_0_2_0_rows(database_path)
    execute(database_path, "UPDATE media_tag SET position = 1024 WHERE media_id = 1 AND tag_id = 40")
    links = "SELECT media_id, tag_id, added_at, position FROM media_tag ORDER BY tag_id, media_id"
    queries = (USER_ROWS, MEDIA_0_2_0_ROWS, links, TAG_ROWS, JOB_KINDS)
    before = [rows(database_path, query) for query in queries]

    migrate(database_path, RELEASE_0_3_2)

    assert [rows(database_path, query) for query in queries] == before
    # No tag has an owner or implies another at first
    assert rows(database_path, "SELECT DISTINCT owner_id FROM tag") == [(None,)]
    assert rows(database_path, "SELECT COUNT(*) FROM tag_implication") == [(0,)]


def test_upgrade_to_0_3_2_splits_names_and_gives_items_their_owners(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_3_0)
    add_0_2_0_rows(database_path)
    add_tags_with_at_signs(database_path)

    migrate(database_path, RELEASE_0_3_2)

    assert rows(database_path, OWNED_TAG_ROWS) == [
        ("album", "trip", None), ("album", "trip_home", None),
        ("character", "hero", "sample_studio"),
        ("copyright", "sample_studio", None),
        ("general", "a_b_c", None), ("general", "ends_with_", None), ("general", "kid", "sample_studio"),
        ("general", "summer", None),
        ("old_copyright", "old_owner", None),
    ]
    assert rows(database_path, "SELECT is_builtin, user_editable FROM namespace WHERE name = 'copyright'") == [(1, 0)]
    # Every item with an owned tag has its owner, once
    assert rows(database_path, (
        "SELECT media_tag.media_id FROM media_tag JOIN tag ON tag.id = media_tag.tag_id "
        "WHERE tag.name = 'sample_studio' ORDER BY media_tag.media_id"
    )) == [(1,), (2,)]
    # The album that lost its '@' follows the album of its new name, in its own order
    assert rows(database_path, "SELECT media_id, position FROM media_tag WHERE tag_id = 55 ORDER BY position") == [
        (2, 1024), (3, 2048), (1, 3072)
    ]
    assert rows(database_path, "SELECT COUNT(*) FROM tag WHERE id = 54") == [(0,)]


def test_upgrade_to_0_3_2_blocks_at_least_what_restrictions_blocked(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_3_0)
    add_0_2_0_rows(database_path)
    add_tags_with_at_signs(database_path)

    migrate(database_path, RELEASE_0_3_2)

    assert rows(database_path, "SELECT term FROM user_restriction WHERE user_id = 5 ORDER BY term") == [
        ("album:trip*",),  # was album:trip@*: cut at the '@', it blocks more, never less
        ("album:trip_home",),
        ("character:hero@sample_studio",),  # names the owned tag now
        ("character:villain@sample_studio",),  # no such tag yet: blocks it once it exists
        ("rating:private",),
    ]
    [(hidden_filters,)] = rows(database_path, "SELECT hidden_filters FROM user_pref WHERE user_id = 5")
    # Each value naming a split tag stays; any other '@' becomes '_', so that every filter still reads
    assert json.loads(str(hidden_filters)) == [
        "kid@sample_studio", "a_b_c", "general:kid@sample_studio|-album:trip_home", "rating:(private|x_y_z)"
    ]


def test_an_admins_copyright_namespace_keeps_its_meaning_under_its_new_name(database_path: Path) -> None:
    """Else a restriction on one of its tags would name an owner, and block nothing."""
    migrate(database_path, RELEASE_0_3_0)
    add_0_2_0_rows(database_path)
    add_tags_with_at_signs(database_path)
    filters = ["-COPYRIGHT:old_owner", "rating:private|-copyright:(a|b),kid", "character:copyright:x"]
    execute(
        database_path,
        "DELETE FROM user_restriction",
        "INSERT INTO user_restriction (user_id, term) VALUES "
        "(5, 'copyright:old_owner'), (5, 'copyright:old*'), (5, 'copyright:kid@home'), (5, 'general:copyright:x')",
        f"UPDATE user_pref SET hidden_filters = '{json.dumps(filters)}'",
        """INSERT INTO setting (key, value) VALUES ('path_template', '"{category}/{copyright}"')""",
    )
    restrictions = "SELECT term FROM user_restriction ORDER BY term"
    hidden_filters = "SELECT hidden_filters FROM user_pref"
    path_template = "SELECT value FROM setting WHERE key = 'path_template'"

    migrate(database_path, RELEASE_0_3_2)

    assert rows(database_path, restrictions) == [
        ("general:copyright:x",), ("old_copyright:kid@home",), ("old_copyright:old*",), ("old_copyright:old_owner",)
    ]
    assert json.loads(str(rows(database_path, hidden_filters)[0][0])) == [
        "-old_copyright:old_owner", "rating:private|-old_copyright:(a|b),kid", "character:copyright:x"
    ]
    assert rows(database_path, path_template) == [('"{category}/{old_copyright}"',)]

    migrate(database_path, RELEASE_0_3_0, downgrade=True)

    assert rows(database_path, restrictions) == [
        ("copyright:kid@home",), ("copyright:old*",), ("copyright:old_owner",), ("general:copyright:x",)
    ]
    assert json.loads(str(rows(database_path, hidden_filters)[0][0])) == [
        "-copyright:old_owner", "rating:private|-copyright:(a|b),kid", "character:copyright:x"
    ]
    assert rows(database_path, path_template) == [('"{category}/{copyright}"',)]


def test_undoing_0_3_2_joins_owners_to_the_names_again(database_path: Path, tmp_path: Path) -> None:
    """The '_' that replaced an '@' stays, and so does the merged album. Implications are forgotten."""
    migrate(database_path, RELEASE_0_3_0)
    add_0_2_0_rows(database_path)
    add_tags_with_at_signs(database_path)
    migrate(database_path, RELEASE_0_3_2)
    execute(
        database_path,
        "INSERT INTO tag_implication (tag_id, implied_tag_id, created_at) VALUES (50, 41, '2026-12-13 10:00:00')",
    )

    migrate(database_path, RELEASE_0_3_0, downgrade=True)

    assert rows(database_path, (
        "SELECT namespace.name, tag.name FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
        "WHERE namespace.fixed_values = 0 ORDER BY namespace.name, tag.name"
    )) == [
        ("album", "trip"), ("album", "trip_home"),
        ("character", "hero@sample_studio"),
        ("copyright", "old_owner"),
        ("general", "a_b_c"), ("general", "ends_with_"), ("general", "kid@sample_studio"), ("general", "summer"),
    ]
    assert rows(database_path, "SELECT is_builtin FROM namespace WHERE name = 'copyright'") == [(0,)]
    # trip, summer, hero, kid and trip_home (merged with trip@home): the owner's link went
    assert rows(database_path, "SELECT tag_id FROM media_tag WHERE media_id = 1 ORDER BY tag_id") == [
        (40,), (41,), (50,), (51,), (55,)
    ]
    fresh_0_3_0 = tmp_path / "fresh.sqlite3"
    migrate(fresh_0_3_0, RELEASE_0_3_0)
    assert comparable(schema(database_path)) == comparable(schema(fresh_0_3_0))


RELEASE_0_3_3 = "0005_release_0_3_3"
RELEASE_0_4_0 = "0006_release_0_4_0"


def test_upgrade_from_0_3_2_keeps_every_link_as_given_by_a_human(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_3_0)
    add_0_2_0_rows(database_path)
    add_tags_with_at_signs(database_path)
    migrate(database_path, RELEASE_0_3_2)
    links = "SELECT media_id, tag_id, added_at, position FROM media_tag ORDER BY tag_id, media_id"
    queries = (USER_ROWS, MEDIA_0_2_0_ROWS, links, OWNED_TAG_ROWS, JOB_KINDS)
    before = [rows(database_path, query) for query in queries]

    migrate(database_path, RELEASE_0_3_3)

    assert [rows(database_path, query) for query in queries] == before
    assert rows(database_path, "SELECT DISTINCT origin FROM media_tag") == [("user",)]
    assert rows(database_path, "SELECT COUNT(*) FROM auto_tag_block") == [(0,)]
    assert rows(database_path, "SELECT COUNT(*) FROM auto_tag_category") == [(0,)]  # every category off


def add_category_settings(database_path: Path) -> None:
    execute(
        database_path,
        "INSERT INTO auto_tag_category (category_tag_id, mode, model) "
        "SELECT tag.id, 'tagging', 'photos' FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
        "WHERE namespace.name = 'category' AND tag.name = 'photo'",
        "INSERT INTO auto_tag_term (category_tag_id, kind, term) SELECT category_tag_id, 'never', 'rating:*' "
        "FROM auto_tag_category",
    )


def test_undoing_0_3_3_forgets_the_taggers_settings_and_keeps_its_tags_as_ordinary_ones(
    database_path: Path, tmp_path: Path
) -> None:
    migrate(database_path, RELEASE_0_3_0)
    add_0_2_0_rows(database_path)
    migrate(database_path, RELEASE_0_3_3)
    execute(database_path, "UPDATE media_tag SET origin = 'auto' WHERE media_id = 4 AND tag_id = 41")
    add_block(database_path, 2, "media_id")
    add_category_settings(database_path)
    links = "SELECT media_id, tag_id, added_at, position FROM media_tag ORDER BY tag_id, media_id"
    before = rows(database_path, links)

    migrate(database_path, RELEASE_0_3_2, downgrade=True)

    assert rows(database_path, links) == before
    fresh_0_3_2 = tmp_path / "fresh.sqlite3"
    migrate(fresh_0_3_2, RELEASE_0_3_2)
    assert comparable(schema(database_path)) == comparable(schema(fresh_0_3_2))


@pytest.mark.parametrize(
    ("former", "release"), [("0006_auto_tag_categories", RELEASE_0_3_3), ("0016_not_duplicate", RELEASE_0_4_0)]
)
def test_a_database_from_before_a_release_is_taken_as_of_it(database_path: Path, former: str, release: str) -> None:
    """0.3.3rc1 and the last development version of 0.4.0 made the same schema in more steps."""
    migrate(database_path, release)
    add_category_settings(database_path)
    execute(database_path, f"UPDATE alembic_version SET version_num = '{former}'")

    migrate(database_path, release)

    assert rows(database_path, "SELECT version_num FROM alembic_version") == [(release,)]
    assert rows(database_path, "SELECT mode, model FROM auto_tag_category") == [("tagging", "photos")]


def test_the_hidden_filters_go_and_restrictions_stay(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_3_0)
    add_0_2_0_rows(database_path)
    add_tags_with_at_signs(database_path)
    migrate(database_path, RELEASE_0_3_3)
    # A restricted rating becomes a highest one: see test_the_update_turns_restricted_ratings_into_a_highest_one.
    others = "SELECT * FROM user_restriction WHERE term NOT LIKE 'rating:%' ORDER BY user_id, term"
    restrictions = rows(database_path, others)
    assert restrictions and rows(database_path, "SELECT * FROM user_pref")

    migrate(database_path, RELEASE_0_4_0)

    assert "user_pref" not in [name for _type, name, _sql in schema(database_path)]
    assert rows(database_path, others) == restrictions


RATINGS_OF_ITEMS = (
    "SELECT media_id, tag.name, origin FROM media_tag JOIN tag ON tag.id = tag_id "
    "WHERE namespace_id = (SELECT id FROM namespace WHERE name = 'rating') ORDER BY media_id"
)


def add_ratings(database_path: Path) -> None:
    """Four items, and an admin's rating added before private: 1 unrated, 2 private from the tagger, 3 the admin's, 4
    unrated and deleted."""
    migrate(database_path, RELEASE_0_3_3)
    rating = "(SELECT id FROM namespace WHERE name = 'rating')"
    execute(
        database_path,
        f"DELETE FROM tag WHERE namespace_id = {rating} AND name = 'private'",
        f"INSERT INTO tag (id, namespace_id, name) VALUES (50, {rating}, 'family'), (51, {rating}, 'private')",
        "INSERT INTO deletion (id, created_at) VALUES (1, '2026-12-20 10:00:00')",
        "INSERT INTO media (id, sha256, storage_path, original_filename, mime_type, width, height, file_size, "
        "taken_at, taken_at_source, imported_at, updated_at, deletion_id) VALUES "
        + ", ".join(
            f"({number}, '{number:064x}', '{number}.jpg', '{number}.jpg', 'image/jpeg', 1, 1, 1, '2026-01-01', 'exif', "
            f"'2026-01-01', '2026-01-01', {'1' if number == 4 else 'NULL'})" for number in range(1, 5)
        ),
        "INSERT INTO media_tag (media_id, tag_id, added_at, origin) VALUES (2, 51, '2026-01-01', 'auto'), "
        "(3, 50, '2026-01-01', 'user')",
        "INSERT INTO auto_tag_block (media_id, tag_id, created_at) VALUES (1, 51, '2026-01-01')",
    )


def test_the_update_orders_the_ratings_and_rates_every_item(database_path: Path) -> None:
    add_ratings(database_path)

    migrate(database_path, RELEASE_0_4_0)

    levels = rows(database_path, "SELECT name, level FROM tag WHERE level IS NOT NULL ORDER BY level")
    assert levels == [("unrated", 0), ("public", 1), ("private", 2), ("family", 3)]
    assert rows(database_path, RATINGS_OF_ITEMS) == [
        (1, "unrated", "user"), (2, "private", "user"), (3, "family", "user"), (4, "unrated", "user")
    ]
    assert rows(database_path, "SELECT COUNT(*) FROM auto_tag_block") == [(0,)]
    # The path template does not name the rating: no file moves.
    assert rows(database_path, "SELECT COUNT(*) FROM job WHERE kind = 'relayout'") == [(0,)]


def rate_the_unrated(database_path: Path) -> None:
    """Private (51), before the update"""
    execute(
        database_path,
        "INSERT INTO media_tag (media_id, tag_id, added_at) VALUES (1, 51, '2026-01-01'), (4, 51, '2026-01-01')",
    )


def test_the_update_adds_no_rating_where_every_item_has_one(database_path: Path) -> None:
    add_ratings(database_path)
    rate_the_unrated(database_path)
    execute(database_path, "INSERT INTO setting (key, value) VALUES ('path_template', '\"{rating}\"')")

    migrate(database_path, RELEASE_0_4_0)

    levels = rows(database_path, "SELECT name, level FROM tag WHERE level IS NOT NULL ORDER BY level")
    assert levels == [("public", 0), ("private", 1), ("family", 2)]
    assert rows(database_path, "SELECT COUNT(*) FROM job WHERE kind = 'relayout'") == [(0,)]


def test_the_update_leaves_an_admins_own_unrated_alone(database_path: Path) -> None:
    add_ratings(database_path)
    execute(
        database_path,
        "UPDATE tag SET name = 'unrated' WHERE id = 50",
        "INSERT INTO tag (namespace_id, name) SELECT id, 'unrated_2' FROM namespace WHERE name = 'rating'",
    )

    migrate(database_path, RELEASE_0_4_0)

    levels = rows(database_path, "SELECT name FROM tag WHERE level IS NOT NULL ORDER BY level")
    assert levels == [("unrated_3",), ("public",), ("private",), ("unrated",), ("unrated_2",)]
    assert rows(database_path, RATINGS_OF_ITEMS) == [
        (1, "unrated_3", "user"), (2, "private", "user"), (3, "unrated", "user"), (4, "unrated_3", "user")
    ]


@pytest.mark.parametrize(("template", "jobs"), [("{rating}/{year}", 1), ("{category}/{year}", 0)])
def test_the_update_moves_files_only_if_folders_go_by_rating(database_path: Path, template: str, jobs: int) -> None:
    add_ratings(database_path)
    execute(database_path, f"INSERT INTO setting (key, value) VALUES ('path_template', '\"{template}\"')")

    migrate(database_path, RELEASE_0_4_0)

    waiting = rows(database_path, "SELECT kind, status, params FROM job WHERE kind = 'relayout'")
    assert waiting == [("relayout", "queued", "{}")] * jobs


@pytest.mark.parametrize(("items", "added"), [(True, "unrated"), (False, "public")])
def test_the_update_adds_a_rating_where_an_admin_had_deleted_all(
    database_path: Path, items: bool, added: str
) -> None:
    add_ratings(database_path)
    ratings = "SELECT id FROM tag WHERE namespace_id = (SELECT id FROM namespace WHERE name = 'rating')"
    for table in ("media_tag", "auto_tag_block"):
        execute(database_path, f"DELETE FROM {table} WHERE tag_id IN ({ratings})")
    execute(database_path, "DELETE FROM tag WHERE namespace_id = (SELECT id FROM namespace WHERE name = 'rating')")
    if not items:
        execute(database_path, "DELETE FROM media")

    migrate(database_path, RELEASE_0_4_0)

    assert rows(database_path, "SELECT name, level FROM tag WHERE level IS NOT NULL") == [(added, 0)]
    rated = [(number, added, "user") for number in range(1, 5)] if items else []
    assert rows(database_path, RATINGS_OF_ITEMS) == rated


HIGHEST_RATINGS = "SELECT username, tag.name FROM user LEFT JOIN tag ON tag.id = max_rating_id ORDER BY username"
RESTRICTIONS = "SELECT username, term FROM user_restriction JOIN user ON user.id = user_id ORDER BY username, term"


def test_the_update_turns_restricted_ratings_into_a_highest_one(database_path: Path) -> None:
    """The order is unrated, public, private, family: each user sees at most what they saw before, and the unrated items
    still."""
    add_ratings(database_path)
    restricted = {
        "a_nothing": [],
        "b_tag_only": ["general:draft"],
        "c_private": ["rating:private", "general:draft"],  # and so family, which is stricter
        "d_strictest": ["rating:family"],
        "e_pattern": ["rating:pri*"],
        "f_unknown": ["rating:secret"],  # no rating yet: one added later is not for this user
        "g_public": ["rating:public"],
        "h_all": ["rating:*"],
        "i_unrated": ["rating:unr*", "rating:private"],  # no such rating yet: the unrated items were not hidden
    }
    for user_id, (username, terms) in enumerate(restricted.items(), start=1):
        execute(
            database_path,
            "INSERT INTO user (id, username, password_hash, role, created_at) "
            f"VALUES ({user_id}, '{username}', 'x', 'user', '2026-01-01')",
            *(f"INSERT INTO user_restriction (user_id, term) VALUES ({user_id}, '{term}')" for term in terms),
        )

    migrate(database_path, RELEASE_0_4_0)

    assert dict(rows(database_path, HIGHEST_RATINGS)) == {
        "a_nothing": None, "b_tag_only": None, "c_private": "public", "d_strictest": "private", "e_pattern": "public",
        "f_unknown": "family", "g_public": "unrated", "h_all": "unrated", "i_unrated": "public",
    }
    assert rows(database_path, RESTRICTIONS) == [("b_tag_only", "general:draft"), ("c_private", "general:draft")]

    migrate(database_path, RELEASE_0_3_3, downgrade=True)

    assert rows(database_path, RESTRICTIONS) == [
        ("b_tag_only", "general:draft"), ("c_private", "general:draft"), ("c_private", "rating:family"),
        ("c_private", "rating:private"), ("d_strictest", "rating:family"), ("e_pattern", "rating:family"),
        ("e_pattern", "rating:private"),
        *((user, f"rating:{name}") for user in ("g_public", "h_all") for name in ("family", "private", "public")),
        ("i_unrated", "rating:family"), ("i_unrated", "rating:private"),
    ]


def test_restrictions_from_the_most_open_rating_stay_without_unrated_items(database_path: Path) -> None:
    """No rating is below public."""
    add_ratings(database_path)
    rate_the_unrated(database_path)
    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at) "
        "VALUES (1, 'sample_user', 'x', 'user', '2026-01-01')",
        "INSERT INTO user_restriction (user_id, term) VALUES (1, 'rating:public')",
    )

    migrate(database_path, RELEASE_0_4_0)

    assert rows(database_path, HIGHEST_RATINGS) == [("sample_user", None)]
    assert rows(database_path, RESTRICTIONS) == [("sample_user", "rating:public")]


def test_the_update_gives_every_album_tag_an_album(database_path: Path) -> None:
    add_ratings(database_path)
    album = "(SELECT id FROM namespace WHERE name = 'album')"
    execute(
        database_path,
        f"INSERT INTO tag (id, namespace_id, name) VALUES (60, {album}, 'vacation_2015'), (61, {album}, 'empty')",
        "INSERT INTO media_tag (media_id, tag_id, added_at) VALUES (1, 60, '2026-02-02 10:00:00'), "
        "(2, 60, '2026-01-01 10:00:00')",
    )

    migrate(database_path, RELEASE_0_4_0)

    albums = rows(database_path, "SELECT tag_id, name, rating_id, created_at < '2026-01-02' FROM album ORDER BY tag_id")
    assert albums == [(60, "vacation 2015", None, 1), (61, "empty", None, 0)]  # since its first photo; else since now


LINKS = "SELECT media_id, tag_id, added_at, position, origin FROM media_tag WHERE tag_id IN (70, 71)"


def add_copyright_tags(database_path: Path) -> None:
    """studio_a (70) on the first item, as its owner's tag gave it; studio_b (71) on none"""
    copyright_id = "(SELECT id FROM namespace WHERE name = 'copyright')"
    execute(
        database_path,
        "INSERT INTO tag (id, namespace_id, name) "
        f"VALUES (70, {copyright_id}, 'studio_a'), (71, {copyright_id}, 'studio_b')",
        "INSERT INTO media_tag (media_id, tag_id, added_at, origin) VALUES (1, 70, '2026-02-02 10:00:00', 'user')",
    )


def test_the_update_marks_copyright_tags_as_following_from_owners(database_path: Path) -> None:
    add_ratings(database_path)
    add_copyright_tags(database_path)
    execute(
        database_path,
        "INSERT INTO tag (id, namespace_id, name) SELECT 72, id, 'summer' FROM namespace WHERE name = 'general'",
        "INSERT INTO media_tag (media_id, tag_id, added_at, origin) VALUES (1, 72, '2026-01-01', 'auto'), "
        "(2, 72, '2026-01-01', 'kept'), (3, 72, '2026-01-01', 'user')",
    )

    migrate(database_path, RELEASE_0_4_0)

    assert rows(database_path, LINKS) == [(1, 70, "2026-02-02 10:00:00", None, "owner")]
    origins = rows(database_path, "SELECT media_id, origin FROM media_tag WHERE tag_id = 72 ORDER BY media_id")
    assert origins == [(1, "auto"), (2, "kept"), (3, "user")]
    assert rows(database_path, "SELECT user_editable FROM namespace WHERE name = 'copyright'") == [(1,)]


YEARS_OF_ITEMS = (
    "SELECT media_id, tag.name, origin FROM media_tag JOIN tag ON tag.id = media_tag.tag_id "
    "JOIN namespace ON namespace.id = tag.namespace_id "
    "WHERE namespace.name = 'meta' AND tag.name GLOB '[0-9][0-9][0-9][0-9]' ORDER BY media_id"
)


def test_the_update_gives_every_item_the_tag_of_its_year(database_path: Path) -> None:
    add_ratings(database_path)
    execute(database_path, "UPDATE media SET taken_at = '1999-12-31 23:59:59.000000' WHERE id = 1")

    migrate(database_path, RELEASE_0_4_0)

    assert rows(database_path, YEARS_OF_ITEMS) == [
        (1, "1999", "user"), (2, "2026", "user"), (3, "2026", "user"), (4, "2026", "user")
    ]


@pytest.mark.parametrize(("kind", "jobs"), [("image", 1), ("video", 0)])
def test_the_update_reads_the_cameras_of_older_images_once(database_path: Path, kind: str, jobs: int) -> None:
    add_ratings(database_path)
    execute(database_path, f"UPDATE media SET media_kind = '{kind}'")

    migrate(database_path, RELEASE_0_4_0)

    waiting = rows(database_path, "SELECT kind, status, params, progress_done FROM job")
    assert waiting == [("camera_info", "queued", "{}", 0)] * jobs


def test_the_update_leaves_the_rest_as_it_was(database_path: Path) -> None:
    """Older deletions wait for their days to pass; no variants, and no pair is said to be no duplicates."""
    add_ratings(database_path)
    media = "SELECT id, sha256, storage_path, taken_at, imported_at, updated_at, deletion_id FROM media ORDER BY id"
    before = rows(database_path, media)

    migrate(database_path, RELEASE_0_4_0)

    assert rows(database_path, media) == before
    assert rows(database_path, "SELECT id, created_at, delete_now FROM deletion") == [(1, "2026-12-20 10:00:00", 0)]
    new_columns = "camera_make, camera_model, software, variant_group, variant_rank"
    assert rows(database_path, f"SELECT DISTINCT {new_columns} FROM media") == [(None,) * 5]
    assert rows(database_path, "SELECT * FROM not_duplicate") == []


def test_undoing_0_4_0_gives_back_the_0_3_3_database(database_path: Path, tmp_path: Path) -> None:
    add_ratings(database_path)
    add_copyright_tags(database_path)
    tags = "SELECT id, namespace_id, name FROM tag ORDER BY id"
    tags_before = rows(database_path, tags)
    copyright_before = rows(database_path, LINKS)
    migrate(database_path, RELEASE_0_4_0)
    ratings = rows(database_path, RATINGS_OF_ITEMS)
    execute(database_path, "INSERT INTO media_tag (media_id, tag_id, added_at) VALUES (2, 71, '2026-02-02 10:00:00')")

    migrate(database_path, RELEASE_0_3_3, downgrade=True)

    fresh_0_3_3 = tmp_path / "fresh.sqlite3"
    migrate(fresh_0_3_3, RELEASE_0_3_3)
    assert comparable(schema(database_path)) == comparable(schema(fresh_0_3_3))
    unrated = rows(database_path, "SELECT id, namespace_id, name FROM tag WHERE name = 'unrated'")
    assert len(unrated) == 1
    assert rows(database_path, tags) == tags_before + unrated  # no tags of years
    assert rows(database_path, YEARS_OF_ITEMS) == []
    assert rows(database_path, RATINGS_OF_ITEMS) == ratings
    assert rows(database_path, LINKS) == copyright_before  # without the one a human set, which 0.3.3 cannot keep
    assert rows(database_path, "SELECT user_editable FROM namespace WHERE name = 'copyright'") == [(0,)]
    assert rows(database_path, "SELECT kind FROM job") == []


RELEASE_0_5_0 = "0016_album_distinct"
# The tables that hold files or point to them, by their names in 0.4.0, with their names now
RENAMED_TABLES = {
    "media": "media_item", "media_tag": "item_tag", "file_move": "file_move", "auto_tag_block": "auto_tag_block",
    "not_duplicate": "not_duplicate",
}


def add_0_4_0_rows(database_path: Path) -> None:
    """Something in every renamed table and column: a video, a deleted item, variants, an album, the tagger's tag.
    Item 4 is what is left of variants: the others were taken out or deleted for good."""
    add_ratings(database_path)
    migrate(database_path, RELEASE_0_4_0)
    general, album = (f"(SELECT id FROM namespace WHERE name = '{name}')" for name in ("general", "album"))
    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at) "
        "VALUES (1, 'kid', 'x', 'user', '2026-01-01')",
        "UPDATE media SET media_kind = 'video', duration_ms = 1500, video_codec = 'h264', audio_codec = 'aac', "
        "bitrate = 900, frame_rate = 29.97 WHERE id = 2",
        "UPDATE media SET camera_make = 'Sample', camera_model = 'One', software = 'Paint', revision = 3, "
        "imported_by_user_id = 1, taken_at_utc_offset_minutes = 60 WHERE id = 1",
        "UPDATE media SET variant_group = 7, variant_rank = 3 - id WHERE id IN (1, 3)",
        "UPDATE media SET variant_group = 2, variant_rank = 1 WHERE id = 4",
        "UPDATE media SET imported_at = '2023-01-01 10:00:00' WHERE id = 3",
        f"INSERT INTO tag (id, namespace_id, name) VALUES (80, {general}, 'summer'), (81, {album}, 'trip')",
        "INSERT INTO album (id, tag_id, name, created_at) VALUES (7, 81, 'The Trip', '2026-01-01')",
        "INSERT INTO media_tag (media_id, tag_id, added_at, position, origin) VALUES "
        "(1, 80, '2026-03-01', NULL, 'auto'), (4, 81, '2026-03-02', 1024, 'user'), (2, 81, '2026-03-03', 512, 'user')",
        "INSERT INTO file_move (id, media_id, from_path, to_path, created_at) "
        "VALUES (4, 3, 'a.jpg', 'b.jpg', '2026-03-04')",
        "INSERT INTO auto_tag_block (media_id, tag_id, created_at) VALUES (3, 80, '2026-03-05')",
        "INSERT INTO not_duplicate (first_id, second_id, created_at) VALUES (1, 2, '2026-03-06')",
    )


def rows_by_column(database_path: Path, table: str, albums: bool = True) -> list[dict[str, object]]:
    """With item_id under its name in 0.4.0, so that both versions compare; without what tells an item's variants.
    albums: with the tags that are albums, and the places in them"""
    left_out = {"variant_group", "variant_rank"} | ({"media_id", "rank"} if table == "media_item" else set())
    if not albums:
        left_out.add("position")
    names = [str(name) for _number, name, *_ in rows(database_path, f"PRAGMA table_info({table})")]
    columns = [name for name in names if name not in left_out]
    of_tags = "" if albums or table != "media_tag" else "WHERE tag_id NOT IN (SELECT tag_id FROM album)"
    found = rows(database_path, f"SELECT {', '.join(columns)} FROM {table} {of_tags} ORDER BY 1, 2")
    return [dict(zip(("media_id" if name == "item_id" else name for name in columns), row)) for row in found]


def structure(database_path: Path) -> dict[str, tuple[object, ...]]:
    """By table: its columns, foreign keys, indexes and constraint names, without their order"""
    found: dict[str, tuple[object, ...]] = {}
    for kind, name, sql in schema(database_path):
        if kind == "table":
            columns = {row[1:] for row in rows(database_path, f"PRAGMA table_info({name})")}
            keys = {row[2:] for row in rows(database_path, f"PRAGMA foreign_key_list({name})")}
            found[name] = (columns, keys, set(re.findall(r"CONSTRAINT (\w+)", sql)))
        else:
            found[name] = (sql.replace('"', ""),)
    return found


def test_the_update_to_0_5_0_keeps_every_row_under_the_new_names(database_path: Path) -> None:
    add_0_4_0_rows(database_path)
    before = {old: rows_by_column(database_path, old, albums=False) for old in RENAMED_TABLES}
    assert all(before.values())

    migrate(database_path, RELEASE_0_5_0)

    after = {old: rows_by_column(database_path, new, albums=False) for old, new in RENAMED_TABLES.items()}
    assert after == before


def test_the_update_to_0_5_0_gives_every_item_a_media_with_its_variants(database_path: Path) -> None:
    add_0_4_0_rows(database_path)
    imported = dict(rows(database_path, "SELECT id, imported_at FROM media"))

    migrate(database_path, RELEASE_0_5_0)

    items = rows(database_path, "SELECT media_id, id FROM media_item ORDER BY media_id, rank")
    media = {media_id: [item for of, item in items if of == media_id] for media_id, _item in items}
    assert sorted(media.values()) == [[2], [3, 1], *([item] for item in sorted(imported) if item > 3)]
    assert not media.keys() & imported.keys()  # no media has the number of an item
    assert dict(rows(database_path, "SELECT id, created_at FROM media")) == {
        media_id: min(imported[item] for item in variants) for media_id, variants in media.items()
    }


def test_undoing_0_5_0_gives_back_the_0_4_0_database(database_path: Path, tmp_path: Path) -> None:
    add_0_4_0_rows(database_path)
    before = {old: rows_by_column(database_path, old) for old in RENAMED_TABLES}
    migrate(database_path, RELEASE_0_5_0)

    migrate(database_path, RELEASE_0_4_0, downgrade=True)

    fresh_0_4_0 = tmp_path / "fresh.sqlite3"
    migrate(fresh_0_4_0, RELEASE_0_4_0)
    assert structure(database_path) == structure(fresh_0_4_0)
    assert {old: rows_by_column(database_path, old) for old in RENAMED_TABLES} == before
    variants = "SELECT id, variant_rank FROM media WHERE variant_rank IS NOT NULL ORDER BY variant_rank"
    assert rows(database_path, variants) == [(3, 0), (1, 2)]  # not the one left alone
    assert len(rows(database_path, "SELECT DISTINCT variant_group FROM media WHERE variant_group IS NOT NULL")) == 1


def test_the_update_to_0_5_0_takes_authors_and_categories_out_of_implications(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_4_0)
    namespaces = dict(rows(database_path, "SELECT name, id FROM namespace"))
    tags = {90: "general", 91: "general", 92: "author", 93: "category"}
    execute(
        database_path,
        *(f"INSERT INTO tag (id, namespace_id, name) VALUES ({tag}, {namespaces[name]}, 'sample_{tag}')"
          for tag, name in tags.items()),
        "INSERT INTO tag_implication (tag_id, implied_tag_id, created_at) VALUES (90, 91, '2026-03-01'), "
        "(90, 92, '2026-03-01'), (91, 93, '2026-03-01'), (92, 90, '2026-03-01'), (93, 91, '2026-03-01')",
    )

    migrate(database_path, RELEASE_0_5_0)

    assert rows(database_path, "SELECT tag_id, implied_tag_id FROM tag_implication") == [(90, 91)]


def add_variants(database_path: Path, *variants: tuple[str, str], deleted: tuple[int, ...] = ()) -> None:
    """A 0.4.0 database whose items 1, 2… are variants of each other in this order, each with its authors and its
    category, as "ab" and "p"."""
    add_ratings(database_path)
    migrate(database_path, RELEASE_0_4_0)
    namespaces = dict(rows(database_path, "SELECT name, id FROM namespace"))
    tag_ids = {"a": 90, "b": 91, "p": 92, "q": 93}
    execute(
        database_path,
        f"DELETE FROM media_tag WHERE tag_id IN (SELECT id FROM tag WHERE namespace_id = {namespaces['category']})",
        *(f"INSERT INTO tag (id, namespace_id, name) VALUES ({tag_id}, "
          f"{namespaces['author' if letter in 'ab' else 'category']}, 'sample_{letter}')"
          for letter, tag_id in tag_ids.items()),
        "INSERT INTO deletion (id, created_at) VALUES (5, '2026-04-01')",
        *(f"UPDATE media SET deletion_id = 5 WHERE id = {item}" for item in deleted),
        *(f"UPDATE media SET variant_group = 1, variant_rank = {item - 1} WHERE id = {item}"
          for item in range(1, len(variants) + 1)),
        *(f"INSERT INTO media_tag (media_id, tag_id, added_at, origin) "
          f"VALUES ({item}, {tag_ids[letter]}, '2026-03-01', '{'auto' if item == 1 else 'user'}')"
          for item, (authors, category) in enumerate(variants, start=1) for letter in authors + category),
    )


@pytest.mark.parametrize(
    "variants, deleted, expected",
    [
        ([("a", "p"), ("a", "p"), ("a", "p")], (), {(1, 2, 3): "ap"}),
        ([("a", "p"), ("b", "p"), ("a", "p")], (), {(1, 3): "ap", (2,): "bp"}),
        ([("a", "p"), ("a", "q"), ("a", "p")], (), {(1, 3): "ap", (2,): "aq"}),
        ([("a", "p"), ("ab", "p"), ("ab", "p")], (), {(1,): "ap", (2,): "abp", (3,): "abp"}),
        ([("", "p"), ("a", ""), ("b", "p")], (), {(1, 2): "ap", (3,): "bp"}),  # an empty value agrees
        ([("", ""), ("", ""), ("", "")], (), {(1, 2, 3): ""}),
        ([("a", "p"), ("b", "p"), ("b", "p")], (1,), {(1,): "ap", (2, 3): "bp"}),  # a deleted one decides nothing
    ],
)
def test_the_update_to_0_5_0_splits_variants_that_differ_in_what_they_share(
    database_path: Path, variants: list[tuple[str, str]], deleted: tuple[int, ...], expected: dict[tuple[int, ...], str]
) -> None:
    add_variants(database_path, *variants, deleted=deleted)

    migrate(database_path, RELEASE_0_5_0)

    found: dict[int, list[int]] = {}
    for media_id, item in rows(database_path, "SELECT media_id, id FROM media_item WHERE id <= 3 ORDER BY rank, id"):
        found.setdefault(media_id, []).append(item)
    shared = {
        tuple(items): "".join(name.removeprefix("sample_") for (name,) in rows(
            database_path,
            f"SELECT name FROM media_author JOIN author ON author.id = author_id WHERE media_id = {media_id} "
            f"UNION ALL SELECT name FROM media JOIN category ON category.id = category_id WHERE media.id = {media_id} "
            "ORDER BY name"
        ))
        for media_id, items in found.items()
    }
    assert shared == expected
    firsts = "SELECT sum(rank = 0) FROM media_item GROUP BY media_id"
    assert {count for (count,) in rows(database_path, firsts)} == {1}
    assert rows(database_path, "SELECT * FROM media WHERE id NOT IN (SELECT media_id FROM media_item)") == []
    assert rows(database_path, "SELECT media_id FROM media_item WHERE media_id IN (SELECT id FROM media_item)") == []
    assert rows(database_path, "SELECT * FROM item_tag WHERE tag_id >= 90") == []


def test_undoing_0_5_0_gives_every_variant_what_they_shared(database_path: Path) -> None:
    add_variants(database_path, ("a", "p"), ("", "p"), ("b", "p"))
    migrate(database_path, RELEASE_0_5_0)

    migrate(database_path, RELEASE_0_4_0, downgrade=True)

    links = (
        "SELECT media_id, name, origin FROM media_tag JOIN tag ON tag.id = tag_id WHERE name LIKE 'sample_%' "
        "ORDER BY 1, 2"
    )
    assert rows(database_path, links) == [
        (1, "sample_a", "user"), (1, "sample_p", "user"), (2, "sample_a", "user"), (2, "sample_p", "user"),
        (3, "sample_b", "user"), (3, "sample_p", "user"),
    ]
    groups = "SELECT id FROM media WHERE variant_group IS NOT NULL ORDER BY variant_rank"
    assert rows(database_path, groups) == [(1,), (2,)]


def add_0_4_0_categories(database_path: Path) -> None:
    """Three, the last first by name; the tagger is on in photo; a general tag and an author have a category's name."""
    add_0_4_0_rows(database_path)
    add_category_settings(database_path)
    execute(
        database_path,
        "INSERT INTO tag (id, namespace_id, name) SELECT 90, id, 'archive' FROM namespace WHERE name = 'category'",
        "INSERT INTO tag (id, namespace_id, name) SELECT 91, id, 'photo' FROM namespace WHERE name = 'general'",
        "INSERT INTO tag (id, namespace_id, name) SELECT 92, id, 'archive' FROM namespace WHERE name = 'author'",
        "INSERT INTO media_tag (media_id, tag_id, added_at) "
        "VALUES (1, 90, '2026-03-01'), (2, 91, '2026-03-01'), (2, 92, '2026-03-01')",
        "INSERT INTO auto_tag_block (media_id, tag_id, created_at) VALUES (2, 90, '2026-03-05')",
    )


CATEGORY_TAGS = "SELECT tag.id FROM tag JOIN namespace ON namespace.id = namespace_id WHERE namespace.name = 'category'"


def test_the_update_to_0_5_0_moves_the_categories_into_a_table_of_their_own(database_path: Path) -> None:
    add_0_4_0_categories(database_path)

    migrate(database_path, RELEASE_0_5_0)

    assert rows(database_path, "SELECT name FROM category ORDER BY id") == [("photo",), ("artwork",), ("archive",)]
    assert rows(database_path, CATEGORY_TAGS) == []
    of_items = (
        "SELECT media_item.id, category.name FROM media_item JOIN media ON media.id = media_id "
        "JOIN category ON category.id = category_id ORDER BY 1"
    )
    assert rows(database_path, of_items) == [(1, "archive"), (3, "archive")]  # they are variants
    assert rows(database_path, "SELECT item_id FROM item_tag WHERE tag_id = 91") == [(2,)]
    settings = "SELECT name, mode, model, kind, term FROM category JOIN auto_tag_category ON category_id = id " \
        "JOIN auto_tag_term USING (category_id)"
    assert rows(database_path, settings) == [("photo", "tagging", "photos", "never", "rating:*")]


def test_undoing_0_5_0_makes_the_categories_tags_again(database_path: Path) -> None:
    add_0_4_0_categories(database_path)
    migrate(database_path, RELEASE_0_5_0)

    migrate(database_path, RELEASE_0_4_0, downgrade=True)

    assert tag_names(database_path, "category") == ["photo", "artwork", "archive"]
    links = "SELECT media_id, namespace.name FROM media_tag JOIN tag ON tag.id = tag_id " \
        "JOIN namespace ON namespace.id = namespace_id WHERE tag.name = 'archive' ORDER BY 1"
    assert rows(database_path, links) == [(1, "category"), (2, "author"), (3, "category")]
    settings = f"SELECT name, mode, model, kind, term FROM ({CATEGORY_TAGS}) AS of JOIN tag ON tag.id = of.id " \
        "JOIN auto_tag_category ON category_tag_id = tag.id JOIN auto_tag_term USING (category_tag_id)"
    assert rows(database_path, settings) == [("photo", "tagging", "photos", "never", "rating:*")]


def add_0_4_0_authors(database_path: Path) -> None:
    """The later one first by name, and one without photos. sample_b is there with and without an owner, a game of a
    studio; items 1 and 2 have them, items 2 and 4 have a character with an owner."""
    add_ratings(database_path)
    migrate(database_path, RELEASE_0_4_0)
    ids = dict(rows(database_path, "SELECT name, id FROM namespace"))
    execute(
        database_path,
        "INSERT INTO tag (id, namespace_id, name, owner_id) VALUES "
        f"(80, {ids['copyright']}, 'sample_studio', NULL), (81, {ids['copyright']}, 'sample_game', 80), "
        f"(90, {ids['author']}, 'sample_b', 81), (91, {ids['author']}, 'sample_a', NULL), "
        f"(92, {ids['author']}, 'sample_b', NULL), (93, {ids['author']}, 'nobody', NULL), "
        f"(94, {ids['general']}, 'sample_b', NULL), (95, {ids['character']}, 'hero', 80), "
        f"(82, {ids['copyright']}, 'other_studio', NULL), (96, {ids['character']}, 'hero', 82)",
        "INSERT INTO media_tag (media_id, tag_id, added_at, origin) VALUES "
        "(1, 90, '2026-03-01', 'user'), (1, 91, '2026-03-01', 'auto'), (1, 92, '2026-03-01', 'user'), "
        "(1, 80, '2026-03-01', 'owner'), (1, 81, '2026-03-01', 'owner'), (2, 90, '2026-03-01', 'user'), "
        "(2, 96, '2026-03-01', 'user'), (2, 82, '2026-03-01', 'owner'), "
        "(3, 94, '2026-03-01', 'user'), (4, 95, '2026-03-01', 'user'), (4, 80, '2026-03-01', 'owner')",
        "INSERT INTO auto_tag_block (media_id, tag_id, created_at) VALUES (2, 91, '2026-03-05')",
        "INSERT INTO user (id, username, password_hash, role, created_at) VALUES (1, 'kid', 'x', 'user', '2026-01-01')",
        "INSERT INTO user_restriction (user_id, term) VALUES (1, 'author:sample_b@sample_game'), "
        "(1, 'author:nobody@sample_game'), (1, 'author:nobody'), (1, 'character:hero@sample_studio')",
    )
    add_category_settings(database_path)
    execute(database_path, "UPDATE auto_tag_term SET term = 'author:sample_b@sample_studio'")


ARTISTS_OF_ITEMS = (
    "SELECT media_item.id, author.name FROM media_item JOIN media_author USING (media_id) "
    "JOIN author ON author.id = author_id ORDER BY 1, 2"
)


def test_the_update_to_0_5_0_moves_the_authors_into_a_table_of_their_own(database_path: Path) -> None:
    add_0_4_0_authors(database_path)

    migrate(database_path, RELEASE_0_5_0)

    names = rows(database_path, "SELECT name FROM author ORDER BY id")
    assert names == [("sample_b",), ("sample_a",), ("nobody",)]
    assert rows(database_path, ARTISTS_OF_ITEMS) == [(1, "sample_a"), (1, "sample_b"), (2, "sample_b")]
    assert tag_names(database_path, "author") == []
    assert rows(database_path, "SELECT item_id FROM item_tag WHERE tag_id = 94") == [(3,)]
    assert rows(database_path, "SELECT * FROM auto_tag_block") == []


def test_the_update_to_0_5_0_keeps_the_copyright_tags_an_authors_owner_brought(database_path: Path) -> None:
    add_0_4_0_authors(database_path)

    migrate(database_path, RELEASE_0_5_0)

    origins = "SELECT item_id, tag_id, origin FROM item_tag WHERE tag_id IN (80, 81, 82) ORDER BY 1, 2"
    assert rows(database_path, origins) == [
        (1, 80, "user"), (1, 81, "user"), (2, 82, "owner"), (4, 80, "owner")
    ]


def test_the_update_to_0_5_0_takes_the_owner_out_of_terms_that_name_an_author(database_path: Path) -> None:
    add_0_4_0_authors(database_path)

    migrate(database_path, RELEASE_0_5_0)

    terms = [term for (term,) in rows(database_path, "SELECT term FROM user_restriction ORDER BY term")]
    assert terms == ["author:nobody", "author:sample_b", "character:hero@sample_studio"]
    assert rows(database_path, "SELECT kind, term FROM auto_tag_term") == [("never", "author:sample_b")]


def test_undoing_0_5_0_makes_the_authors_tags_again(database_path: Path) -> None:
    add_0_4_0_authors(database_path)
    migrate(database_path, RELEASE_0_5_0)

    migrate(database_path, RELEASE_0_4_0, downgrade=True)

    assert tag_names(database_path, "author") == ["sample_b", "sample_a", "nobody"]
    links = "SELECT media_id, namespace.name, tag.name FROM media_tag JOIN tag ON tag.id = tag_id " \
        "JOIN namespace ON namespace.id = namespace_id WHERE tag.name LIKE 'sample__' ORDER BY 1, 3"
    assert rows(database_path, links) == [
        (1, "author", "sample_a"), (1, "author", "sample_b"), (2, "author", "sample_b"), (3, "general", "sample_b")
    ]


def add_0_4_0_albums(database_path: Path) -> None:
    """Variants 1 and 3 are in different places of the first album, only 3 is in the second, and nothing is in the
    third. A photo has a tag of the first one's name."""
    add_0_4_0_rows(database_path)
    ids = dict(rows(database_path, "SELECT name, id FROM namespace"))
    ratings = dict(rows(database_path, f"SELECT name, id FROM tag WHERE namespace_id = {ids['rating']}"))
    [(album_tag,)] = rows(database_path, "SELECT min(id) FROM album_tag")
    execute(
        database_path,
        f"INSERT INTO tag (id, namespace_id, name) VALUES (82, {ids['album']}, 'a_holiday'), "
        f"(83, {ids['album']}, 'empty'), (84, {ids['character']}, 'trip')",
        f"UPDATE album SET rating_id = {min(ratings.values())}",
        "INSERT INTO album (id, tag_id, name, created_at) VALUES (5, 82, 'a holiday', '2026-01-02'), "
        "(6, 83, 'The Trip', '2026-01-03')",
        f"INSERT INTO album_tag_link (album_id, tag_id) VALUES (7, {album_tag})",
        "INSERT INTO media_tag (media_id, tag_id, added_at, position, origin) VALUES "
        "(1, 81, '2026-03-04', 2048, 'user'), (3, 81, '2026-03-01', 256, 'user'), "
        "(3, 82, '2026-03-05', 1024, 'user'), (4, 84, '2026-03-06', NULL, 'user')",
        "INSERT INTO auto_tag_block (media_id, tag_id, created_at) VALUES (4, 83, '2026-03-07'), (4, 84, '2026-03-07')",
        "INSERT INTO tag_implication (tag_id, implied_tag_id, created_at) VALUES (80, 84, '2026-03-08'), "
        "(80, 81, '2026-03-08'), (82, 80, '2026-03-08')",
    )


ALBUMS_OF_ITEMS = (
    "SELECT album.tag, media_item.id, position, date(added_at) FROM media_item JOIN album_media USING (media_id) "
    "JOIN album ON album.id = album_id ORDER BY 1, 3, 2"
)
SAID_OF_ALBUMS = "SELECT id, name, rating_id, created_at FROM album ORDER BY id"


def test_the_update_to_0_5_0_puts_whole_media_into_albums(database_path: Path) -> None:
    add_0_4_0_albums(database_path)
    said = rows(database_path, SAID_OF_ALBUMS)

    migrate(database_path, RELEASE_0_5_0)

    assert rows(database_path, ALBUMS_OF_ITEMS) == [
        ("a_holiday", 1, 1024, "2026-03-05"), ("a_holiday", 3, 1024, "2026-03-05"),
        ("trip", 1, 256, "2026-03-04"), ("trip", 3, 256, "2026-03-04"),
        ("trip", 2, 512, "2026-03-03"), ("trip", 4, 1024, "2026-03-02"),
    ]
    assert rows(database_path, "SELECT id, tag FROM album ORDER BY id") == [(5, "a_holiday"), (6, "empty"), (7, "trip")]
    assert rows(database_path, SAID_OF_ALBUMS) == said
    assert len(rows(database_path, "SELECT * FROM album_tag_link WHERE album_id = 7")) == 1
    assert tag_names(database_path, "album") == []
    assert rows(database_path, "SELECT item_id FROM item_tag WHERE tag_id = 84") == [(4,)]
    assert rows(database_path, "SELECT tag_id FROM auto_tag_block WHERE item_id = 4") == [(84,)]
    assert rows(database_path, "SELECT tag_id, implied_tag_id FROM tag_implication") == [(80, 84)]


def test_undoing_0_5_0_makes_the_albums_tags_again(database_path: Path) -> None:
    add_0_4_0_albums(database_path)
    said = rows(database_path, SAID_OF_ALBUMS)
    migrate(database_path, RELEASE_0_5_0)

    migrate(database_path, RELEASE_0_4_0, downgrade=True)

    links = "SELECT tag.name, media_id, position, origin FROM media_tag JOIN album USING (tag_id) " \
        "JOIN tag ON tag.id = tag_id ORDER BY 1, 3, 2"
    assert rows(database_path, links) == [
        ("a_holiday", 1, 1024, "user"), ("a_holiday", 3, 1024, "user"),
        ("trip", 1, 256, "user"), ("trip", 3, 256, "user"), ("trip", 2, 512, "user"), ("trip", 4, 1024, "user"),
    ]
    assert rows(database_path, SAID_OF_ALBUMS) == said
    assert len(rows(database_path, "SELECT * FROM album_tag_link WHERE album_id = 7")) == 1
    assert sorted(tag_names(database_path, "album")) == ["a_holiday", "empty", "trip"]
    of_albums = "SELECT DISTINCT namespace.name FROM album JOIN tag ON tag.id = tag_id " \
        "JOIN namespace ON namespace.id = namespace_id"
    assert rows(database_path, of_albums) == [("album",)]  # not the photo's tag of the same name


def test_the_update_to_0_5_0_restricts_users_from_the_albums_themselves(database_path: Path) -> None:
    """Up and down again; user 1 has one of them by name and by pattern."""
    add_0_4_0_albums(database_path)
    terms = {
        1: ["album:trip", "album:tr*", "album:Trip", "general:draft", "album_2:trip"],
        2: ["album:*"],
        3: ["album:gone", "album:empt", "album:t_ip*", "album:trip@owner", "character:trip"],
    }
    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at) VALUES "
        "(2, 'user_2', 'x', 'user', '2026-01-01'), (3, 'user_3', 'x', 'user', '2026-01-01')",
        *(f"INSERT INTO user_restriction (user_id, term) VALUES ({user}, '{term}')"
          for user, of_user in terms.items() for term in of_user),
    )
    others = [(1, "album_2:trip"), (1, "general:draft"), (3, "character:trip")]
    stored = "SELECT user_id, term FROM user_restriction ORDER BY 1, 2"

    migrate(database_path, RELEASE_0_5_0)

    albums = "SELECT user_id, tag FROM album_restriction JOIN album ON album.id = album_id ORDER BY 1, 2"
    restricted = [(1, "trip"), (2, "a_holiday"), (2, "empty"), (2, "trip")]
    assert rows(database_path, albums) == restricted
    assert rows(database_path, stored) == others

    migrate(database_path, RELEASE_0_4_0, downgrade=True)

    assert rows(database_path, stored) == sorted([*others, *((user, f"album:{tag}") for user, tag in restricted)])


def test_the_update_to_0_5_0_chooses_no_authors_for_albums(database_path: Path) -> None:
    add_0_4_0_albums(database_path)

    migrate(database_path, RELEASE_0_5_0)

    assert rows(database_path, "SELECT DISTINCT authors_chosen FROM album") == [(0,)]
    assert rows(database_path, "SELECT * FROM album_author") == []


def test_albums_are_told_to_be_different_once(database: Database) -> None:
    """Stored in one order only, else a pair could be there twice."""
    with pytest.raises(IntegrityError, match="order"), database.engine.begin() as connection:
        for album_id in (1, 2):
            values = {"id": album_id, "tag": f"album_{album_id}"}
            connection.execute(text("INSERT INTO album (id, tag, name, created_at) VALUES (:id, :tag, '', 0)"), values)
        connection.execute(text("INSERT INTO album_distinct (first_id, second_id) VALUES (2, 1)"))


def test_a_new_server_has_no_cameras_to_read(database: Database, database_path: Path) -> None:
    assert rows(database_path, "SELECT kind FROM job") == []


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO auto_tag_category (category_id, mode) SELECT id, 'sometimes' FROM category LIMIT 1",
        "INSERT INTO auto_tag_category (category_id, mode, model) SELECT id, 'off', 'paintings' FROM category LIMIT 1",
        "INSERT INTO auto_tag_category (category_id, mode) SELECT id, 'off' FROM category LIMIT 1; "
        "INSERT INTO auto_tag_term (category_id, kind, term) "
        "SELECT category_id, 'maybe', 'x' FROM auto_tag_category",
    ],
)
def test_refuses_unknown_modes_models_and_kinds(database: Database, statement: str) -> None:
    with pytest.raises(IntegrityError), database.engine.begin() as connection:
        for one in statement.split("; "):
            connection.execute(text(one))
