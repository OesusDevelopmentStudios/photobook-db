# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Every media item has the meta: tag of the year it was taken in, e.g. meta:2015. Undoing it removes them."""

from collections.abc import Sequence

from alembic import op

revision: str = "0012_year_tags"
down_revision: str | None = "0011_copyright_by_hand"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

META = "(SELECT id FROM namespace WHERE name = 'meta')"
YEAR = "strftime('%Y', media.taken_at)"
YEAR_TAGS = f"SELECT id FROM tag WHERE namespace_id = {META} AND name GLOB '[0-9][0-9][0-9][0-9]'"


def upgrade() -> None:
    op.execute(f"INSERT INTO tag (namespace_id, name) SELECT DISTINCT {META}, {YEAR} FROM media")
    op.execute(
        "INSERT INTO media_tag (media_id, tag_id, added_at, origin) "
        f"SELECT media.id, tag.id, media.imported_at, 'user' FROM media "
        f"JOIN tag ON tag.namespace_id = {META} AND tag.name = {YEAR}"
    )


def downgrade() -> None:
    op.execute(f"DELETE FROM media_tag WHERE tag_id IN ({YEAR_TAGS})")
    op.execute(f"DELETE FROM tag WHERE id IN ({YEAR_TAGS})")
