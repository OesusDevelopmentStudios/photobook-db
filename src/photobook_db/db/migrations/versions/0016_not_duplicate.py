# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The admin can say that two photos or videos are no duplicates, though they look nearly the same."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_not_duplicate"
down_revision: str | None = "0015_variants"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "not_duplicate"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("first_id", sa.Integer(), nullable=False),
        sa.Column("second_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("first_id < second_id", name="ck_not_duplicate_order"),
        sa.ForeignKeyConstraint(
            ["first_id"], ["media.id"], name="fk_not_duplicate_first_id_media", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["second_id"], ["media.id"], name="fk_not_duplicate_second_id_media", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("first_id", "second_id", name="pk_not_duplicate"),
    )
    op.create_index("ix_not_duplicate_second_id", TABLE, ["second_id"])


def downgrade() -> None:
    op.drop_table(TABLE)
