# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Photos and videos can be linked as variants of each other."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_variants"
down_revision: str | None = "0014_delete_now"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("variant_group", "variant_rank")
INDEX = "ix_media_variant_group_variant_rank"


def upgrade() -> None:
    for name in COLUMNS:
        op.add_column("media", sa.Column(name, sa.Integer(), nullable=True))

    op.create_index(INDEX, "media", COLUMNS)


def downgrade() -> None:
    op.drop_index(INDEX, "media")
    for name in COLUMNS:
        op.drop_column("media", name)
