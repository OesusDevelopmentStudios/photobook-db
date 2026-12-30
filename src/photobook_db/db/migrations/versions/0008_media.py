# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The table media: one work, whose variants are its media_item rows. Until now only items with variants had a number in
common; now each item belongs to a media, alone or with its variants.
media_item is made anew, as SQLite cannot add a column that must have a value and points to another table; the migration
runs with foreign keys off for that (db/_migrations.py)."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_media"
down_revision: str | None = "0007_media_item"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEPT_COLUMNS = (
    "id, sha256, storage_path, original_filename, mime_type, width, height, file_size, taken_at, taken_at_source, "
    "taken_at_utc_offset_minutes, imported_at, updated_at, imported_by_user_id, revision, media_kind, camera_make, "
    "camera_model, software, duration_ms, video_codec, audio_codec, bitrate, frame_rate, deletion_id"
)
# After the highest item's number: a media's never is that of one of its items, so mistaking them shows at once
MEDIA_ID = (
    "(SELECT max(id) FROM media_item) "
    "+ CASE WHEN variant_group IS NULL THEN id ELSE min(id) OVER (PARTITION BY variant_group) END"
)
# An item alone in its media has no group
GROUP = "CASE WHEN count(*) OVER (PARTITION BY media_id) > 1 THEN media_id END"
RANK_IN_GROUP = "CASE WHEN count(*) OVER (PARTITION BY media_id) > 1 THEN rank END"


def upgrade() -> None:
    op.create_table(
        "media",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_media"),
    )
    op.execute(
        "INSERT INTO media (id, created_at) SELECT media_id, min(imported_at) "
        f"FROM (SELECT {MEDIA_ID} AS media_id, imported_at FROM media_item) GROUP BY media_id"
    )
    _make_items_anew(
        [
            sa.Column("media_id", sa.Integer(), nullable=False),
            sa.Column("rank", sa.Integer(), nullable=False, server_default="0"),
            sa.ForeignKeyConstraint(["media_id"], ["media.id"], name="fk_media_item_media_id_media"),
        ],
        "media_id, rank",
        f"{MEDIA_ID}, coalesce(variant_rank, 0)",
        [["media_id", "rank"], ["rank", "media_id"]],
    )
    # Only the deleted ones: SQLite would else look for the others with it, which are nearly all
    op.create_index(
        "ix_media_item_deletion_id", "media_item", ["deletion_id"], sqlite_where=sa.text("deletion_id IS NOT NULL")
    )


def downgrade() -> None:
    _make_items_anew(
        [
            sa.Column("variant_group", sa.Integer(), nullable=True),
            sa.Column("variant_rank", sa.Integer(), nullable=True),
        ],
        "variant_group, variant_rank",
        f"{GROUP}, {RANK_IN_GROUP}",
        [["variant_group", "variant_rank"], ["deletion_id"]],
    )
    op.drop_table("media")


def _make_items_anew(
    definition: list[sa.schema.SchemaItem], columns: str, values: str, indexes: list[list[str]]
) -> None:
    """With these columns in the place of those that say what an item's variants are"""
    op.create_table(
        "media_item_new",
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
        *definition,
        sa.CheckConstraint(
            "taken_at_source IN ('exif', 'file_mtime', 'import_time', 'container')",
            name=op.f("ck_media_item_taken_at_source"),  # op.f: the naming convention is not applied again
        ),
        sa.CheckConstraint("media_kind IN ('image', 'video')", name=op.f("ck_media_item_media_kind")),
        sa.ForeignKeyConstraint(
            ["imported_by_user_id"], ["user.id"], name="fk_media_item_imported_by_user_id_user", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["deletion_id"], ["deletion.id"], name="fk_media_item_deletion_id_deletion"),
        sa.PrimaryKeyConstraint("id", name="pk_media_item"),
        sa.UniqueConstraint("sha256", name="uq_media_item_sha256"),
        sa.UniqueConstraint("storage_path", name="uq_media_item_storage_path"),
    )
    op.execute(
        f"INSERT INTO media_item_new ({KEPT_COLUMNS}, {columns}) "
        f"SELECT {KEPT_COLUMNS}, {values} FROM media_item ORDER BY id"
    )
    op.drop_table("media_item")
    op.rename_table("media_item_new", "media_item")
    for index in (["taken_at", "id"], ["imported_at", "id"], *indexes):
        op.create_index(f"ix_media_item_{'_'.join(index)}", "media_item", index)
