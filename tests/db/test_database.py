# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import json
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
from photobook_db.db.models import Base, Media, Namespace, Tag, media_tag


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
        image = Media(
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
        session.execute(media_tag.insert().values(media_id=image.id, tag_id=tag.id))
        session.commit()
        return image.id


def test_creates_tables_in_empty_database(database: Database) -> None:
    table_names = set(inspect(database.engine).get_table_names())

    assert {"namespace", "tag", "media", "media_tag"} <= table_names


def test_adds_builtin_namespaces(database: Database) -> None:
    with database.session() as session:
        namespaces = {namespace.name: namespace for namespace in session.scalars(select(Namespace))}

    assert set(namespaces) == {"category", "author", "character", "rating", "album", "general", "meta"}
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
        image_count = len(session.scalars(select(Media)).all())
        namespace_count = len(session.scalars(select(Namespace)).all())
    second_opening.close()

    assert image_count == 1
    assert namespace_count == 7  # the built-in namespaces are not added twice


def test_models_match_migrations(database: Database) -> None:
    with database.engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)

    assert differences == [], "The models differ from the migrations; add a migration for the change."


def test_migrations_can_be_undone_and_redone(database: Database) -> None:
    migrate_database(database.engine, "base", downgrade=True)
    assert "media" not in inspect(database.engine).get_table_names()

    migrate_database(database.engine, "head")
    assert "media" in inspect(database.engine).get_table_names()


def test_deleting_media_removes_its_tag_links(database: Database) -> None:
    media_id = add_media_with_tag(database)

    with database.session() as session:
        session.execute(delete(Media).where(Media.id == media_id))
        session.commit()
        remaining_links = session.execute(select(media_tag)).all()

    assert remaining_links == []


def test_tag_names_are_unique_within_a_namespace(database: Database) -> None:
    with database.session() as session:
        general = session.scalars(select(Namespace).where(Namespace.name == "general")).one()
        session.add_all([Tag(namespace_id=general.id, name="summer"), Tag(namespace_id=general.id, name="summer")])

        with pytest.raises(IntegrityError):
            session.commit()


def test_takes_videos_with_their_own_date(database: Database) -> None:
    media_id = add_media_with_tag(database)
    with database.session() as session:
        video = session.get(Media, media_id)
        video.media_kind = "video"
        video.taken_at_source = "container"
        video.duration_ms = 222400
        video.frame_rate = 29.97
        session.commit()

    with database.session() as session:
        stored = session.get(Media, media_id)
        assert (stored.media_kind, stored.taken_at_source, stored.frame_rate) == ("video", "container", 29.97)


def test_refuses_an_unknown_kind(database: Database) -> None:
    media_id = add_media_with_tag(database)
    with database.session() as session, pytest.raises(IntegrityError):
        session.get(Media, media_id).media_kind = "sound"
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
    [media_sql] = [sql for kind, name, sql in schema(database_path) if name == "media"]

    assert "CONSTRAINT ck_media_taken_at_source CHECK" in media_sql
    assert "CONSTRAINT ck_media_media_kind CHECK" in media_sql


def test_deleting_media_removes_what_refers_to_it(database: Database, database_path: Path) -> None:
    media_id = add_media_with_tag(database)
    execute(database_path, "INSERT INTO file_move (media_id, from_path, to_path, created_at) "
                           f"VALUES ({media_id}, 'a.jpg', 'b.jpg', '2025-01-01 00:00:00')")

    with database.session() as session:
        session.execute(delete(Media).where(Media.id == media_id))
        session.commit()

    assert rows(database_path, "SELECT COUNT(*) FROM media_tag") == [(0,)]
    assert rows(database_path, "SELECT COUNT(*) FROM file_move") == [(0,)]


def test_without_stored_ratings_the_defaults_become_tags(database_path: Path) -> None:
    open_database(database_path).close()

    assert tag_names(database_path, "rating") == ["public", "private"]


RELEASE_0_1_0 = "0001"
RELEASE_0_2_0 = "0002_release_0_2_0"


def migrate(database_path: Path, revision: str, downgrade: bool = False) -> None:
    """As the server migrates: on its connection, foreign keys off meanwhile. Unlike open_database(), it can stop
    before the latest revision, so that a test can add rows as they were then."""
    engine = create_sqlite_engine(database_path)
    migrate_database(engine, revision, downgrade)
    engine.dispose()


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
        for namespace, name in [("rating", "public"), ("category", "photo"), ("meta", "hi_res")]:
            tag = session.scalars(select(Tag).join(Namespace).where(Namespace.name == namespace, Tag.name == name))
            found = tag.one_or_none() or Tag(
                namespace_id=session.scalars(select(Namespace.id).where(Namespace.name == namespace)).one(), name=name
            )
            session.add(found)
            session.flush()
            session.execute(media_tag.insert().values(media_id=media_id, tag_id=found.id, added_at=now()))
        session.commit()
    database.close()

    migrate(database_path, RELEASE_0_1_0, downgrade=True)

    assert rows(database_path, (
        "SELECT namespace.name || ':' || tag.name FROM image_tag JOIN tag ON tag.id = image_tag.tag_id "
        "JOIN namespace ON namespace.id = tag.namespace_id ORDER BY tag.id"
    )) == [("rating:public",), ("category:photo",), ("general:summer",)]
    assert "meta" not in {name for (name,) in rows(database_path, "SELECT name FROM namespace")}
    assert tag_names(database_path, "rating") == ["public"]  # private was a value only
    assert tag_names(database_path, "category") == ["photo"]  # so was artwork
    assert rows(database_path, SETTING_ROWS) == [("rating_values", '["public", "private"]')]


# The schema of 0.1.0 cannot hold a video; going back must not lose one quietly.
def test_undoing_0_2_0_refuses_while_videos_are_stored(database: Database, database_path: Path) -> None:
    media_id = add_media_with_tag(database)
    with database.session() as session:
        session.get(Media, media_id).media_kind = "video"
        session.commit()
    database.close()

    with pytest.raises(RuntimeError, match="videos are stored"):
        migrate(database_path, RELEASE_0_1_0, downgrade=True)

    assert rows(database_path, "SELECT COUNT(*) FROM media") == [(1,)]


DELETE_PERMISSION = "0003_delete_permission"
USER_ROWS = "SELECT id, username, password_hash, role, created_at FROM user ORDER BY id"


def test_the_delete_permission_starts_off_and_goes_without_losing_users(database_path: Path) -> None:
    migrate(database_path, RELEASE_0_2_0)
    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at) "
        "VALUES (5, 'sample_user', 'x', 'user', '2024-05-01 09:00:00'), "
        "(6, 'admin_user', 'y', 'admin', '2024-05-01 09:00:00')",
    )
    users = rows(database_path, USER_ROWS)

    migrate(database_path, DELETE_PERMISSION)

    assert rows(database_path, "SELECT id, may_delete_media FROM user ORDER BY id") == [(5, 0), (6, 0)]
    execute(database_path, "UPDATE user SET may_delete_media = 1 WHERE id = 5")

    migrate(database_path, RELEASE_0_2_0, downgrade=True)

    engine = create_sqlite_engine(database_path)
    columns = {column["name"] for column in inspect(engine).get_columns("user")}
    engine.dispose()
    assert "may_delete_media" not in columns
    assert rows(database_path, USER_ROWS) == users


DELETIONS = "0004_deletions"
MEDIA_0_2_0_ROWS = (
    "SELECT id, sha256, storage_path, original_filename, mime_type, width, height, file_size, taken_at, "
    "taken_at_source, imported_at, updated_at, imported_by_user_id, revision, media_kind FROM media ORDER BY id"
)


def test_deletions_come_and_go_without_losing_media(database_path: Path) -> None:
    """Undoing it brings deleted media back: without the column, nothing says they were deleted."""
    migrate(database_path, DELETE_PERMISSION)
    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at, may_delete_media) "
        "VALUES (5, 'sample_user', 'x', 'user', '2024-05-01 09:00:00', 1)",
        "INSERT INTO media (id, sha256, storage_path, original_filename, mime_type, width, height, file_size, "
        "taken_at, taken_at_source, imported_at, updated_at, imported_by_user_id, revision, media_kind) VALUES "
        f"(3, '{'ab' * 32}', 'photo/beach.jpg', 'beach.jpg', 'image/jpeg', 40, 30, 1234, '2024-05-01 10:00:00', "
        "'exif', '2024-05-02 10:00:00', '2024-05-03 10:00:00', 5, 0, 'image'), "
        f"(8, '{'cd' * 32}', 'photo/dunes.png', 'dunes.png', 'image/png', 64, 48, 987, '2024-06-01 10:00:00', "
        "'file_mtime', '2024-06-02 11:00:00', '2024-06-02 11:00:00', NULL, 1, 'image')",
    )
    media = rows(database_path, MEDIA_0_2_0_ROWS)

    migrate(database_path, DELETIONS)

    assert rows(database_path, MEDIA_0_2_0_ROWS) == media
    assert rows(database_path, "SELECT id, deletion_id FROM media ORDER BY id") == [(3, None), (8, None)]
    execute(
        database_path,
        "INSERT INTO deletion (id, user_id, created_at, media_count) VALUES (1, 5, '2026-12-01 10:00:00', 1)",
        "UPDATE media SET deletion_id = 1 WHERE id = 8",
    )

    migrate(database_path, DELETE_PERMISSION, downgrade=True)

    assert rows(database_path, MEDIA_0_2_0_ROWS) == media
    assert rows(database_path, "SELECT name FROM sqlite_master WHERE name = 'deletion'") == []


ALBUM_ORDER = "0005_album_order"


def test_albums_get_positions_in_their_old_order_and_lose_them_on_the_way_back(database_path: Path) -> None:
    """0.2's order: when each item was added, then its file name. Other tags get no position."""
    migrate(database_path, DELETIONS)
    execute(
        database_path,
        "INSERT INTO media (id, sha256, storage_path, original_filename, mime_type, width, height, file_size, "
        "taken_at, taken_at_source, imported_at, updated_at, revision, media_kind) VALUES "
        + ", ".join(
            f"({media_id}, '{media_id:064x}', 'photo/{name}', '{name}', 'image/jpeg', 4, 3, 10, '2024-05-01 10:00:00', "
            "'exif', '2024-05-02 10:00:00', '2024-05-02 10:00:00', 0, 'image')"
            for media_id, name in ((1, "lake.jpg"), (2, "hills.jpg"), (3, "beach.jpg"), (4, "city.jpg"))
        ),
        "INSERT INTO tag (id, namespace_id, name) SELECT 40, id, 'trip' FROM namespace WHERE name = 'album'",
        "INSERT INTO tag (id, namespace_id, name) SELECT 41, id, 'summer' FROM namespace WHERE name = 'general'",
        "INSERT INTO media_tag (media_id, tag_id, added_at) VALUES "
        "(1, 40, '2025-02-01 00:00:00'), (2, 40, '2025-01-01 00:00:00'), (3, 40, '2025-02-01 00:00:00'), "
        "(1, 41, '2025-03-01 00:00:00'), (4, 41, '2025-03-01 00:00:00')",
    )
    links = "SELECT media_id, tag_id, added_at FROM media_tag ORDER BY tag_id, media_id"
    before = rows(database_path, links)

    migrate(database_path, ALBUM_ORDER)

    assert rows(database_path, "SELECT media_id, position FROM media_tag WHERE tag_id = 40 ORDER BY position") == [
        (2, 1024), (3, 2048), (1, 3072)  # hills first; then beach and lake, added at the same moment, by name
    ]
    assert rows(database_path, "SELECT position FROM media_tag WHERE tag_id = 41") == [(None,), (None,)]

    migrate(database_path, DELETIONS, downgrade=True)

    assert rows(database_path, links) == before


NO_FOLDER_IMPORTS = "0006_no_folder_imports"
JOB_KINDS = "SELECT id, kind, status FROM job ORDER BY id"


def test_folder_import_jobs_go_and_the_others_stay(database_path: Path) -> None:
    migrate(database_path, ALBUM_ORDER)
    execute(
        database_path,
        "INSERT INTO job (id, kind, status, params, progress_done, created_at) VALUES "
        "(1, 'folder_import', 'done', '{\"source_subdir\": \"trip\"}', 3, '2026-11-01 10:00:00'), "
        "(2, 'relayout', 'done', '{}', 0, '2026-11-02 10:00:00'), "
        "(3, 'folder_import', 'queued', '{\"source_subdir\": \"\"}', 0, '2026-11-03 10:00:00')",
    )

    migrate(database_path, NO_FOLDER_IMPORTS)

    assert rows(database_path, JOB_KINDS) == [(2, "relayout", "done")]

    migrate(database_path, ALBUM_ORDER, downgrade=True)

    assert rows(database_path, JOB_KINDS) == [(2, "relayout", "done")]


IMPORT_FAILURES = "0007_import_failures"


def test_import_failures_come_and_go(database_path: Path) -> None:
    migrate(database_path, NO_FOLDER_IMPORTS)

    migrate(database_path, IMPORT_FAILURES)

    execute(
        database_path,
        "INSERT INTO user (id, username, password_hash, role, created_at, may_delete_media) "
        "VALUES (5, 'sample_user', 'x', 'user', '2024-05-01 09:00:00', 0)",
        "INSERT INTO import_failure (user_id, file_name, code, title, detail, created_at) "
        "VALUES (5, 'notes.jpg', 'unsupported_media_type', 'Not a supported image', NULL, '2026-12-04 10:00:00')",
    )
    assert rows(database_path, "SELECT user_id, file_name FROM import_failure") == [(5, "notes.jpg")]

    migrate(database_path, NO_FOLDER_IMPORTS, downgrade=True)

    assert rows(database_path, "SELECT name FROM sqlite_master WHERE name = 'import_failure'") == []
    assert rows(database_path, "SELECT id, username FROM user") == [(5, "sample_user")]
