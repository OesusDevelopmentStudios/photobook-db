# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Ratings get an order, the most open first: public, private, then the admin's own in the order they were added.
Every media item has a rating from now on: one without gets the most open, which changes nothing for anybody, as an
unrated item was visible to everyone. Ratings are nobody's but a human's: the tagger's become ordinary ones, and its
blocks of them go. If the path template names the rating, a job moves the files.
Undoing it forgets the order; the ratings stay."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0007_ratings_in_order"
down_revision: str | None = "0006_no_hidden_filters"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RATINGS = "SELECT id FROM tag WHERE namespace_id = (SELECT id FROM namespace WHERE name = 'rating')"


def upgrade() -> None:
    op.add_column("tag", sa.Column("level", sa.Integer(), nullable=True))
    connection = op.get_bind()
    order = "ORDER BY CASE name WHEN 'public' THEN 0 WHEN 'private' THEN 1 ELSE 2 END, id"
    rating_ids = list(connection.scalars(sa.text(f"{RATINGS} {order}")))
    if not rating_ids:  # an admin deleted them all
        connection.execute(
            sa.text("INSERT INTO tag (namespace_id, name) SELECT id, 'public' FROM namespace WHERE name = 'rating'")
        )
        rating_ids = list(connection.scalars(sa.text(RATINGS)))

    for level, rating_id in enumerate(rating_ids):
        connection.execute(sa.text("UPDATE tag SET level = :level WHERE id = :id"), {"level": level, "id": rating_id})

    connection.execute(sa.text(f"UPDATE media_tag SET origin = 'user' WHERE tag_id IN ({RATINGS})"))
    connection.execute(sa.text(f"DELETE FROM auto_tag_block WHERE tag_id IN ({RATINGS})"))
    now = datetime.now(UTC).replace(tzinfo=None)
    rated = connection.execute(
        sa.text(
            "INSERT INTO media_tag (media_id, tag_id, added_at, origin) SELECT id, :rating, :now, 'user' FROM media "
            f"WHERE NOT EXISTS (SELECT 1 FROM media_tag WHERE media_id = media.id AND tag_id IN ({RATINGS}))"
        ).bindparams(sa.bindparam("now", type_=sa.DateTime())),
        {"rating": rating_ids[0], "now": now},
    )
    path_template = connection.scalar(sa.text("SELECT value FROM setting WHERE key = 'path_template'"))
    if rated.rowcount > 0 and path_template is not None and "{rating}" in json.loads(path_template):
        connection.execute(
            sa.text(
                "INSERT INTO job (kind, status, params, progress_done, created_at) "
                "VALUES ('relayout', 'queued', '{}', 0, :now)"
            ).bindparams(sa.bindparam("now", type_=sa.DateTime())),
            {"now": now},
        )


def downgrade() -> None:
    op.drop_column("tag", "level")
