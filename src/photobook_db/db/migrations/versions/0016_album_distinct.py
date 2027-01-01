# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Albums that look the same may be said to be different ones."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_album_distinct"
down_revision: str | None = "0015_album_author"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "album_distinct",
        sa.Column("first_id", sa.Integer(), nullable=False),
        sa.Column("second_id", sa.Integer(), nullable=False),
        sa.CheckConstraint("first_id < second_id", name="ck_album_distinct_order"),
        sa.ForeignKeyConstraint(
            ["first_id"], ["album.id"], name="fk_album_distinct_first_id_album", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["second_id"], ["album.id"], name="fk_album_distinct_second_id_album", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("first_id", "second_id", name="pk_album_distinct"),
    )
    op.create_index("ix_album_distinct_second_id", "album_distinct", ["second_id"])


def downgrade() -> None:
    op.drop_table("album_distinct")
