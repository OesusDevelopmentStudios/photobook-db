# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The camera and the software an image's file names. Files stored before are read by a job, queued here: once."""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0013_camera_info"
down_revision: str | None = "0012_year_tags"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("camera_make", "camera_model", "software")


def upgrade() -> None:
    for name in COLUMNS:
        op.add_column("media", sa.Column(name, sa.String(), nullable=True))

    has_images = op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM media WHERE media_kind = 'image')"))
    if has_images:
        job = sa.table(
            "job", sa.column("kind"), sa.column("status"), sa.column("params"), sa.column("progress_done"),
            sa.column("created_at", sa.DateTime()),
        )
        now = datetime.now(UTC).replace(tzinfo=None)
        op.bulk_insert(
            job, [{"kind": "camera_info", "status": "queued", "params": "{}", "progress_done": 0, "created_at": now}]
        )


def downgrade() -> None:
    op.execute("DELETE FROM job WHERE kind = 'camera_info'")
    for name in COLUMNS:
        op.drop_column("media", name)
