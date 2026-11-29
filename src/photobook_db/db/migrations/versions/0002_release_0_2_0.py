# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""From 0.1.0 to 0.2.0 in one step:
- the built-in namespace "meta", for tags the server sets from the file itself; users cannot edit them, so
  namespaces say whether users may;
- namespaces with fixed values, rating and category: their values are their tags, so the ratings the settings
  listed become tags (also with no image), and so do the categories photo and artwork;
- what the server stores is media, photos and videos: the tables image and image_tag become media and media_tag
  (image_id becomes media_id, also in file_move and in relayout jobs), with a video's kind, duration, codecs,
  bitrate and frame rate, and its recording time as a date source;
- the image upload limit's setting is called max_image_upload_bytes, next to the new one for videos;
- when each tag was put on a medium: an album's media are in the order they were added to it. Links from before
  get their medium's import time, the only date known for them.
The tables are made anew and the rows copied, so that every constraint and index is named after its new table;
the migration runs with foreign keys off for that (db/_migrations.py)."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0002_release_0_2_0"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

META_NAMESPACE = "meta"
RATING_NAMESPACE = "rating"
CATEGORY_NAMESPACE = "category"
RATING_VALUES_SETTING = "rating_values"
IMAGE_UPLOAD_LIMIT_SETTINGS = ("max_upload_bytes", "max_image_upload_bytes")  # in 0.1.0, in 0.2.0
DEFAULT_RATING_VALUES = ["public", "private"]  # what a server without the setting allowed
DEFAULT_CATEGORIES = ["photo", "artwork"]

# The columns both versions of the media table have, in their order
SHARED_COLUMNS = (
    "id", "sha256", "storage_path", "original_filename", "mime_type", "width", "height", "file_size", "taken_at",
    "taken_at_source", "taken_at_utc_offset_minutes", "imported_at", "updated_at", "imported_by_user_id", "revision",
)
NEW_FILE_MOVE = "file_move_new"

namespace_table = sa.table(
    "namespace",
    sa.column("id", sa.Integer()),
    sa.column("name", sa.String()),
    sa.column("single_value", sa.Boolean()),
    sa.column("is_builtin", sa.Boolean()),
    sa.column("user_editable", sa.Boolean()),
    sa.column("created_at", sa.DateTime()),
)


def upgrade() -> None:
    _add_meta_namespace()
    _fix_values()
    _rename_setting(*IMAGE_UPLOAD_LIMIT_SETTINGS)
    _create_media_tables()
    columns = ", ".join(SHARED_COLUMNS)
    op.execute(f"INSERT INTO media ({columns}) SELECT {columns} FROM image")  # every one an image
    op.execute(
        "INSERT INTO media_tag (media_id, tag_id, added_at) "
        "SELECT image_id, tag_id, (SELECT imported_at FROM image WHERE image.id = image_tag.image_id) FROM image_tag"
    )
    _move_file_moves(old="image", new="media")
    _rename_relayout_keys(old="image", new="media")
    op.drop_table("image_tag")
    op.drop_table("image")


def downgrade() -> None:
    # The version before knows no videos: going back with videos stored would lose them.
    videos = op.get_bind().execute(sa.text("SELECT COUNT(*) FROM media WHERE media_kind = 'video'")).scalar()
    if videos:
        raise RuntimeError(f"{videos} videos are stored; the schema of 0.1.0 cannot hold them")

    _create_image_tables()
    columns = ", ".join(SHARED_COLUMNS)
    op.execute(f"INSERT INTO image ({columns}) SELECT {columns} FROM media")
    op.execute("INSERT INTO image_tag (image_id, tag_id) SELECT media_id, tag_id FROM media_tag")
    _move_file_moves(old="media", new="image")
    _rename_relayout_keys(old="media", new="image")
    op.drop_table("media_tag")
    op.drop_table("media")
    _unfix_values()
    _rename_setting(*reversed(IMAGE_UPLOAD_LIMIT_SETTINGS))
    _remove_meta_namespace()


def _add_meta_namespace() -> None:
    op.add_column("namespace", sa.Column("user_editable", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.bulk_insert(
        namespace_table,
        [
            {
                "name": META_NAMESPACE,
                "single_value": False,  # a file has a kind, a type, a size class…
                "is_builtin": True,
                "user_editable": False,
                "created_at": datetime.now(UTC).replace(tzinfo=None),
            }
        ],
    )


def _remove_meta_namespace() -> None:
    meta_id = f"(SELECT id FROM namespace WHERE name = '{META_NAMESPACE}')"
    op.execute(f"DELETE FROM image_tag WHERE tag_id IN (SELECT id FROM tag WHERE namespace_id = {meta_id})")
    op.execute(f"DELETE FROM tag WHERE namespace_id = {meta_id}")
    op.execute(f"DELETE FROM namespace WHERE name = '{META_NAMESPACE}'")
    op.drop_column("namespace", "user_editable")


def _fix_values() -> None:
    op.add_column("namespace", sa.Column("fixed_values", sa.Boolean(), nullable=False, server_default=sa.false()))
    connection = op.get_bind()
    connection.execute(
        sa.text("UPDATE namespace SET fixed_values = 1 WHERE name IN (:rating, :category)"),
        {"rating": RATING_NAMESPACE, "category": CATEGORY_NAMESPACE},
    )

    stored = connection.execute(
        sa.text("SELECT value FROM setting WHERE key = :key"), {"key": RATING_VALUES_SETTING}
    ).scalar()
    values = {
        RATING_NAMESPACE: DEFAULT_RATING_VALUES if stored is None else json.loads(stored),
        CATEGORY_NAMESPACE: DEFAULT_CATEGORIES,
    }
    for namespace, names in values.items():
        for name in names:  # in their order: the tags' ids keep it
            connection.execute(
                sa.text(
                    "INSERT OR IGNORE INTO tag (namespace_id, name) "
                    "SELECT id, :name FROM namespace WHERE name = :namespace"
                ),
                {"name": name, "namespace": namespace},
            )
    connection.execute(sa.text("DELETE FROM setting WHERE key = :key"), {"key": RATING_VALUES_SETTING})


def _unfix_values() -> None:
    connection = op.get_bind()
    ratings = connection.execute(
        sa.text(
            "SELECT tag.name FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
            "WHERE namespace.name = :namespace ORDER BY tag.id"
        ),
        {"namespace": RATING_NAMESPACE},
    ).scalars().all()
    connection.execute(
        sa.text("INSERT OR REPLACE INTO setting (key, value) VALUES (:key, :value)"),
        {"key": RATING_VALUES_SETTING, "value": json.dumps(list(ratings))},
    )
    # Values that no image has were only values before; as tags they would be suggested to users.
    connection.execute(
        sa.text(
            "DELETE FROM tag WHERE namespace_id IN (SELECT id FROM namespace WHERE name IN (:rating, :category)) "
            "AND id NOT IN (SELECT tag_id FROM image_tag)"
        ),
        {"rating": RATING_NAMESPACE, "category": CATEGORY_NAMESPACE},
    )
    op.drop_column("namespace", "fixed_values")


def _rename_setting(old: str, new: str) -> None:
    op.get_bind().execute(sa.text("UPDATE setting SET key = :new WHERE key = :old"), {"old": old, "new": new})


def _move_file_moves(old: str, new: str) -> None:
    """file_move refers to the new table: made anew under another name, filled, and renamed once the old is gone."""
    op.create_table(
        NEW_FILE_MOVE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(f"{new}_id", sa.Integer(), nullable=False),
        sa.Column("from_path", sa.String(), nullable=False),
        sa.Column("to_path", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            [f"{new}_id"], [f"{new}.id"], name=f"fk_file_move_{new}_id_{new}", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_file_move"),
    )
    op.execute(
        f"INSERT INTO {NEW_FILE_MOVE} (id, {new}_id, from_path, to_path, created_at) "
        f"SELECT id, {old}_id, from_path, to_path, created_at FROM file_move"
    )
    op.drop_table("file_move")
    op.rename_table(NEW_FILE_MOVE, "file_move")


def _rename_relayout_keys(old: str, new: str) -> None:
    connection = op.get_bind()
    jobs = connection.execute(sa.text("SELECT id, params, result FROM job WHERE kind = 'relayout'")).all()
    for job_id, params_json, result_json in jobs:
        params = _renamed(json.loads(params_json), f"{old}_ids", f"{new}_ids")
        result = None if result_json is None else json.loads(result_json)
        if result is not None and "failed" in result:
            result["failed"] = [_renamed(failure, f"{old}_id", f"{new}_id") for failure in result["failed"]]

        connection.execute(
            sa.text("UPDATE job SET params = :params, result = :result WHERE id = :id"),
            {"id": job_id, "params": json.dumps(params), "result": None if result is None else json.dumps(result)},
        )


def _renamed(values: dict[str, object], old: str, new: str) -> dict[str, object]:
    return {new if key == old else key: value for key, value in values.items()}


def _create_media_tables() -> None:
    op.create_table(
        "media",
        *_shared_columns(),
        sa.Column("media_kind", sa.String(), nullable=False, server_default="image"),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("video_codec", sa.String(), nullable=True),
        sa.Column("audio_codec", sa.String(), nullable=True),
        sa.Column("bitrate", sa.Integer(), nullable=True),
        sa.Column("frame_rate", sa.Float(), nullable=True),
        sa.CheckConstraint(
            "taken_at_source IN ('exif', 'file_mtime', 'import_time', 'container')",
            name=op.f("ck_media_taken_at_source"),  # op.f: the naming convention is not applied again
        ),
        sa.CheckConstraint("media_kind IN ('image', 'video')", name=op.f("ck_media_media_kind")),
        *_shared_constraints("media"),
    )
    op.create_index("ix_media_taken_at_id", "media", ["taken_at", "id"])
    op.create_index("ix_media_imported_at_id", "media", ["imported_at", "id"])
    op.create_table(
        "media_tag",
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["media_id"], ["media.id"], name="fk_media_tag_media_id_media", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_media_tag_tag_id_tag"),
        sa.PrimaryKeyConstraint("media_id", "tag_id", name="pk_media_tag"),
    )
    op.create_index("ix_media_tag_tag_id_media_id", "media_tag", ["tag_id", "media_id"])
    op.create_index("ix_media_tag_tag_id_added_at_media_id", "media_tag", ["tag_id", "added_at", "media_id"])


def _create_image_tables() -> None:
    """As 0.1.0 made them, also its CHECK constraint's name, which the naming convention prefixed twice."""
    op.create_table(
        "image",
        *_shared_columns(),
        sa.CheckConstraint(
            "taken_at_source IN ('exif', 'file_mtime', 'import_time')", name=op.f("ck_image_ck_image_taken_at_source")
        ),
        *_shared_constraints("image"),
    )
    op.create_index("ix_image_taken_at_id", "image", ["taken_at", "id"])
    op.create_index("ix_image_imported_at_id", "image", ["imported_at", "id"])
    op.create_table(
        "image_tag",
        sa.Column("image_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["image_id"], ["image.id"], name="fk_image_tag_image_id_image", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_image_tag_tag_id_tag"),
        sa.PrimaryKeyConstraint("image_id", "tag_id", name="pk_image_tag"),
    )
    op.create_index("ix_image_tag_tag_id_image_id", "image_tag", ["tag_id", "image_id"])


def _shared_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_path", sa.String(), nullable=False),
        sa.Column("original_filename", sa.String(), nullable=False),
        sa.Column("mime_type", sa.String(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("file_size", sa.Integer(), nullable=False),
        sa.Column("taken_at", sa.DateTime(), nullable=False),
        sa.Column("taken_at_source", sa.String(), nullable=False),
        sa.Column("taken_at_utc_offset_minutes", sa.Integer(), nullable=True),
        sa.Column("imported_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("imported_by_user_id", sa.Integer(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    ]


def _shared_constraints(table: str) -> list[sa.Constraint]:
    return [
        sa.ForeignKeyConstraint(
            ["imported_by_user_id"], ["user.id"], name=f"fk_{table}_imported_by_user_id_user", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.UniqueConstraint("sha256", name=f"uq_{table}_sha256"),
        sa.UniqueConstraint("storage_path", name=f"uq_{table}_storage_path"),
    ]
