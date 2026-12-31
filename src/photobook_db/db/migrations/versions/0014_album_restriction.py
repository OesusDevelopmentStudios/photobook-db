# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A user is restricted from an album itself, not from a word that names it. Each term album:trip or album:trip* becomes
the albums it names now; one that names none goes."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_album_restriction"
down_revision: str | None = "0013_album_media"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OF_ALBUMS = "substr(term, 1, 6) = 'album:'"


def upgrade() -> None:
    op.create_table(
        "album_restriction",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("album_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_album_restriction_user_id_user", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["album_id"], ["album.id"], name="fk_album_restriction_album_id_album", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "album_id", name="pk_album_restriction"),
    )
    op.create_index("ix_album_restriction_album_id", "album_restriction", ["album_id"])
    op.execute(
        "INSERT INTO album_restriction (user_id, album_id) SELECT DISTINCT user_id, album.id FROM user_restriction "
        "JOIN album ON term = 'album:' || tag OR (substr(term, -1) = '*' "
        "AND substr('album:' || tag, 1, length(term) - 1) = substr(term, 1, length(term) - 1)) "
        f"WHERE {OF_ALBUMS}"
    )
    op.execute(f"DELETE FROM user_restriction WHERE {OF_ALBUMS}")


def downgrade() -> None:
    op.execute(
        "INSERT INTO user_restriction (user_id, term) SELECT user_id, 'album:' || tag FROM album_restriction "
        "JOIN album ON album.id = album_id"
    )
    op.drop_table("album_restriction")
