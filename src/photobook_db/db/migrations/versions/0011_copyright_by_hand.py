# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Users set copyright tags too. A tag has the origin "owner" if it follows from the other tags' owners, as every
copyright tag did so far. Undoing it takes off the ones set by hand."""

from collections.abc import Sequence

from alembic import op

revision: str = "0011_copyright_by_hand"
down_revision: str | None = "0010_album_ratings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COPYRIGHT_TAGS = (
    "SELECT tag.id FROM tag JOIN namespace ON namespace.id = tag.namespace_id WHERE namespace.name = 'copyright'"
)


def upgrade() -> None:
    _allow_origins("'user', 'auto', 'kept', 'owner'")
    op.execute(f"UPDATE media_tag SET origin = 'owner' WHERE tag_id IN ({COPYRIGHT_TAGS})")
    op.execute("UPDATE namespace SET user_editable = 1 WHERE name = 'copyright'")


def downgrade() -> None:
    op.execute(f"DELETE FROM media_tag WHERE tag_id IN ({COPYRIGHT_TAGS}) AND origin != 'owner'")
    op.execute(f"UPDATE media_tag SET origin = 'user' WHERE tag_id IN ({COPYRIGHT_TAGS})")
    op.execute("UPDATE namespace SET user_editable = 0 WHERE name = 'copyright'")
    _allow_origins("'user', 'auto', 'kept'")


def _allow_origins(origins: str) -> None:
    """SQLite cannot change a constraint, so the column is made again: quicker than a copy of the whole table."""
    op.execute(
        "ALTER TABLE media_tag ADD COLUMN new_origin VARCHAR DEFAULT 'user' NOT NULL "
        f"CONSTRAINT ck_media_tag_origin CHECK (new_origin IN ({origins}))"
    )
    op.execute("UPDATE media_tag SET new_origin = origin WHERE origin != 'user'")
    op.execute("ALTER TABLE media_tag DROP COLUMN origin")
    op.execute("ALTER TABLE media_tag RENAME COLUMN new_origin TO origin")
