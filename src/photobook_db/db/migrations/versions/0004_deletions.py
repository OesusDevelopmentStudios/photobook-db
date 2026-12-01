# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Deleting media hides them first: a deletion records who deleted what and when, and its media point to it."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_deletions"
down_revision: str | None = "0003_delete_permission"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "deletion",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("media_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_deletion_user_id_user", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_deletion"),
    )
    with op.batch_alter_table("media") as media:
        media.add_column(sa.Column("deletion_id", sa.Integer(), nullable=True))
        media.create_foreign_key("fk_media_deletion_id_deletion", "deletion", ["deletion_id"], ["id"])
        media.create_index("ix_media_deletion_id", ["deletion_id"])


def downgrade() -> None:
    with op.batch_alter_table("media") as media:
        media.drop_index("ix_media_deletion_id")
        media.drop_constraint("fk_media_deletion_id_deletion", type_="foreignkey")
        media.drop_column("deletion_id")

    op.drop_table("deletion")
