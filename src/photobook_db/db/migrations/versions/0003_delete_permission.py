# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An admin may allow a user to delete photos and videos; nobody may at first."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_delete_permission"
down_revision: str | None = "0002_release_0_2_0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("user", sa.Column("may_delete_media", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("user", "may_delete_media")
