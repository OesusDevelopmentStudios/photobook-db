# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The admin can delete for good what users deleted, without waiting for its days to pass."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_delete_now"
down_revision: str | None = "0013_camera_info"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("deletion", sa.Column("delete_now", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("deletion", "delete_now")
