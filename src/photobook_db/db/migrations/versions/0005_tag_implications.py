# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Tag implications: an item with a tag also gets the tags it implies (house → building), as the admin sets them.
Undoing it forgets the implications; the tags they gave stay, as ordinary tags."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_tag_implications"
down_revision: str | None = "0004_tag_owners"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tag_implication",
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("implied_tag_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_tag_implication_tag_id_tag", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["implied_tag_id"], ["tag.id"], name="fk_tag_implication_implied_tag_id_tag", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("tag_id", "implied_tag_id", name="pk_tag_implication"),
    )
    op.create_index("ix_tag_implication_implied_tag_id", "tag_implication", ["implied_tag_id"])


def downgrade() -> None:
    op.drop_index("ix_tag_implication_implied_tag_id", "tag_implication")
    op.drop_table("tag_implication")
