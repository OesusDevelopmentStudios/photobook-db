# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album has the authors of its media, unless others are chosen for it."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_album_author"
down_revision: str | None = "0014_album_restriction"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("album", sa.Column("authors_chosen", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "album_author",
        sa.Column("album_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["album_id"], ["album.id"], name="fk_album_author_album_id_album", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["author_id"], ["author.id"], name="fk_album_author_author_id_author", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("album_id", "author_id", name="pk_album_author"),
    )
    op.create_index("ix_album_author_author_id", "album_author", ["author_id"])


def downgrade() -> None:
    """Chosen authors are lost: albums had none."""
    op.drop_table("album_author")
    op.drop_column("album", "authors_chosen")
