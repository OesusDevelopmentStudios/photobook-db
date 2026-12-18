# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Tags given automatically:
- each tag of an item has an origin: "user" (a human gave it; every existing tag), "auto" (the tagger), or "kept"
  (the tagger, then a human confirmed it);
- blocks: a tag the tagger never adds to an item again.
Undoing it makes the automatic tags ordinary ones and forgets the blocks."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_tag_origins"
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


def downgrade() -> None:
    op.drop_index("ix_auto_tag_block_tag_id", "auto_tag_block")
    op.drop_table("auto_tag_block")
    op.drop_column("media_tag", "origin")
