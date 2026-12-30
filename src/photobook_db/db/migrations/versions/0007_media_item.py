# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tables media and media_tag become media_item and item_tag, and media_id becomes item_id: a row is one file, while
media is to be the name of the work its variants belong to. Nothing else changes.
The tables are made anew and the rows copied, so that every constraint and index is named after its new table; the
migration runs with foreign keys off for that (db/_migrations.py)."""

from collections.abc import Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from alembic import op

revision: str = "0007_media_item"
down_revision: str | None = "0006_release_0_4_0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ITEM_COLUMNS = (
    "id, sha256, storage_path, original_filename, mime_type, width, height, file_size, taken_at, taken_at_source, "
    "taken_at_utc_offset_minutes, imported_at, updated_at, imported_by_user_id, revision, media_kind, camera_make, "
    "camera_model, software, duration_ms, video_codec, audio_codec, bitrate, frame_rate, deletion_id, variant_group, "
    "variant_rank"
)


@dataclass(frozen=True)
class Names:
    item: str  # the table of the files
    link: str  # the table of their tags
    key: str  # the column that names a file in other tables
    order_check: str  # 0.4.0 has the naming convention's prefix twice


OLD = Names("media", "media_tag", "media_id", "ck_not_duplicate_ck_not_duplicate_order")
NEW = Names("media_item", "item_tag", "item_id", "ck_not_duplicate_order")


def upgrade() -> None:
    _rename(OLD, NEW)


def downgrade() -> None:
    _rename(NEW, OLD)


def _rename(old: Names, new: Names) -> None:
    _create_items(new)
    op.execute(f"INSERT INTO {new.item} ({ITEM_COLUMNS}) SELECT {ITEM_COLUMNS} FROM {old.item} ORDER BY id")
    _create_links(new)
    op.execute(
        f"INSERT INTO {new.link} ({new.key}, tag_id, added_at, position, origin) "
        f"SELECT {old.key}, tag_id, added_at, position, origin FROM {old.link}"
    )
    _create_link_indexes(new)

    _make_anew("file_move", f"id, {new.key}, from_path, to_path, created_at",
               f"id, {old.key}, from_path, to_path, created_at", _file_move(new))
    _make_anew("auto_tag_block", f"{new.key}, tag_id, created_at", f"{old.key}, tag_id, created_at", _block(new))
    op.create_index("ix_auto_tag_block_tag_id", "auto_tag_block", ["tag_id"])
    pair = "first_id, second_id, created_at"
    _make_anew("not_duplicate", pair, pair, _not_duplicate(new))
    op.create_index("ix_not_duplicate_second_id", "not_duplicate", ["second_id"])

    op.drop_table(old.link)
    op.drop_table(old.item)


def _make_anew(table: str, new_columns: str, old_columns: str, definition: list[sa.schema.SchemaItem]) -> None:
    """For a table that keeps its name: made under another one, which it takes once the old table is gone."""
    op.create_table(f"{table}_new", *definition)
    op.execute(f"INSERT INTO {table}_new ({new_columns}) SELECT {old_columns} FROM {table}")
    op.drop_table(table)
    op.rename_table(f"{table}_new", table)


def _create_items(names: Names) -> None:
    table = names.item
    op.create_table(
        table,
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
        sa.Column("media_kind", sa.String(), nullable=False, server_default="image"),
        sa.Column("camera_make", sa.String(), nullable=True),
        sa.Column("camera_model", sa.String(), nullable=True),
        sa.Column("software", sa.String(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("video_codec", sa.String(), nullable=True),
        sa.Column("audio_codec", sa.String(), nullable=True),
        sa.Column("bitrate", sa.Integer(), nullable=True),
        sa.Column("frame_rate", sa.Float(), nullable=True),
        sa.Column("deletion_id", sa.Integer(), nullable=True),
        sa.Column("variant_group", sa.Integer(), nullable=True),
        sa.Column("variant_rank", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "taken_at_source IN ('exif', 'file_mtime', 'import_time', 'container')",
            name=op.f(f"ck_{table}_taken_at_source"),  # op.f: the naming convention is not applied again
        ),
        sa.CheckConstraint("media_kind IN ('image', 'video')", name=op.f(f"ck_{table}_media_kind")),
        sa.ForeignKeyConstraint(
            ["imported_by_user_id"], ["user.id"], name=f"fk_{table}_imported_by_user_id_user", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["deletion_id"], ["deletion.id"], name=f"fk_{table}_deletion_id_deletion"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.UniqueConstraint("sha256", name=f"uq_{table}_sha256"),
        sa.UniqueConstraint("storage_path", name=f"uq_{table}_storage_path"),
    )
    for columns in (["taken_at", "id"], ["imported_at", "id"], ["variant_group", "variant_rank"], ["deletion_id"]):
        op.create_index(f"ix_{table}_{'_'.join(columns)}", table, columns)


def _create_links(names: Names) -> None:
    table, key = names.link, names.key
    op.create_table(
        table,
        sa.Column(key, sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=True),
        # The constraint within the column: SQLite could not drop the column otherwise, as undoing 0.3.3 does
        sa.Column(
            "origin",
            sa.String(),
            sa.CheckConstraint("origin IN ('user', 'auto', 'kept', 'owner')", name=op.f(f"ck_{table}_origin")),
            nullable=False,
            server_default="user",
        ),
        sa.ForeignKeyConstraint(
            [key], [f"{names.item}.id"], name=f"fk_{table}_{key}_{names.item}", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name=f"fk_{table}_tag_id_tag"),
        sa.PrimaryKeyConstraint(key, "tag_id", name=f"pk_{table}"),
    )


def _create_link_indexes(names: Names) -> None:
    """After the rows: quicker than keeping them up to date with each one"""
    for columns in (["tag_id", names.key], ["tag_id", "added_at", names.key], ["tag_id", "position"]):
        op.create_index(f"ix_{names.link}_{'_'.join(columns)}", names.link, columns)


def _file_move(names: Names) -> list[sa.schema.SchemaItem]:
    return [
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column(names.key, sa.Integer(), nullable=False),
        sa.Column("from_path", sa.String(), nullable=False),
        sa.Column("to_path", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        _to_item("file_move", names.key, names),
        sa.PrimaryKeyConstraint("id", name="pk_file_move"),
    ]


def _block(names: Names) -> list[sa.schema.SchemaItem]:
    return [
        sa.Column(names.key, sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        _to_item("auto_tag_block", names.key, names),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_auto_tag_block_tag_id_tag", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint(names.key, "tag_id", name="pk_auto_tag_block"),
    ]


def _not_duplicate(names: Names) -> list[sa.schema.SchemaItem]:
    return [
        sa.Column("first_id", sa.Integer(), nullable=False),
        sa.Column("second_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("first_id < second_id", name=op.f(names.order_check)),
        _to_item("not_duplicate", "first_id", names),
        _to_item("not_duplicate", "second_id", names),
        sa.PrimaryKeyConstraint("first_id", "second_id", name="pk_not_duplicate"),
    ]


def _to_item(table: str, column: str, names: Names) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{names.item}.id"], name=f"fk_{table}_{column}_{names.item}", ondelete="CASCADE"
    )
