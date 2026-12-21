# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album may have a rating of its own; without one it is as strict as its strictest photo or video.
Undoing it forgets the ratings chosen for albums."""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_album_ratings"
down_revision: str | None = "0009_albums"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # SQLite's own ALTER TABLE: no copy of the table; the constraint belongs to the column, so it goes with it
    op.execute("ALTER TABLE album ADD COLUMN rating_id INTEGER CONSTRAINT fk_album_rating_id_tag REFERENCES tag (id)")


def downgrade() -> None:
    op.drop_column("album", "rating_id")
