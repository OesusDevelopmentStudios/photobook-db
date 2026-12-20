# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""From 0.3.2 to 0.3.3 in one step:
- each tag of an item has an origin: "user" (a human gave it; every existing tag), "auto" (the tagger), or "kept"
  (the tagger, then a human confirmed it);
- blocks: a tag the tagger never adds to an item again;
- how the tagger treats each category: its mode, its picture model, and the terms for the items it skips and the tags
  it never adds. A category without a row is off.
Undoing it forgets the categories' settings and the blocks, and makes the automatic tags ordinary ones.

A database of the pre-release 0.3.3rc1 has this schema under the revision 0006_auto_tag_categories: the server renames
that before migrating (see _migrations.py)."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_release_0_3_3"
down_revision: str | None = "0004_release_0_3_2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # SQLite's own ALTER TABLE: no copy of the table; the constraint belongs to the column, so it goes with it
    op.execute(
        "ALTER TABLE media_tag ADD COLUMN origin VARCHAR DEFAULT 'user' NOT NULL "
        "CONSTRAINT ck_media_tag_origin CHECK (origin IN ('user', 'auto', 'kept'))"
    )

    op.create_table(
        "auto_tag_block",
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_id"], ["media.id"], name="fk_auto_tag_block_media_id_media", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_auto_tag_block_tag_id_tag", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("media_id", "tag_id", name="pk_auto_tag_block"),
    )
    op.create_index("ix_auto_tag_block_tag_id", "auto_tag_block", ["tag_id"])

    op.create_table(
        "auto_tag_category",
        sa.Column("category_tag_id", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=True),
        sa.CheckConstraint("mode IN ('off', 'learning', 'tagging')", name=op.f("ck_auto_tag_category_mode")),
        sa.CheckConstraint("model IN ('drawings', 'photos')", name=op.f("ck_auto_tag_category_model")),
        sa.ForeignKeyConstraint(
            ["category_tag_id"], ["tag.id"], name="fk_auto_tag_category_category_tag_id_tag", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("category_tag_id", name="pk_auto_tag_category"),
    )
    op.create_table(
        "auto_tag_term",
        sa.Column("category_tag_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("term", sa.String(), nullable=False),
        sa.CheckConstraint("kind IN ('skip', 'never')", name=op.f("ck_auto_tag_term_kind")),
        sa.ForeignKeyConstraint(
            ["category_tag_id"],
            ["auto_tag_category.category_tag_id"],
            name="fk_auto_tag_term_category_tag_id_auto_tag_category",
            ondelete="CASCADE",
            onupdate="CASCADE",  # a renamed category's settings move to the new tag
        ),
        sa.PrimaryKeyConstraint("category_tag_id", "kind", "term", name="pk_auto_tag_term"),
    )


def downgrade() -> None:
    op.drop_table("auto_tag_term")
    op.drop_table("auto_tag_category")
    op.drop_index("ix_auto_tag_block_tag_id", "auto_tag_block")
    op.drop_table("auto_tag_block")
    op.drop_column("media_tag", "origin")
