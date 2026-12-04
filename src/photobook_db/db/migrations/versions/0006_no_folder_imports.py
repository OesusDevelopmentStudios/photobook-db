# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Folder imports are gone, and their jobs with them: a queued one would only fail for want of a handler. Undoing this
cannot bring them back."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_no_folder_imports"
down_revision: str | None = "0005_album_order"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("DELETE FROM job WHERE kind = 'folder_import'"))


def downgrade() -> None:
    pass
