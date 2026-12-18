# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""How the tagger treats each category: its mode, its picture model, and the terms for the items it skips and the tags
it never adds. A category without a row is off. Undoing it forgets them."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_auto_tag_categories"
down_revision: str | None = "0005_tag_origins"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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
