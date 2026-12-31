# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Authors and categories no longer imply other tags, nor are they implied: those implications go. The media keep the
tags they have from them."""

from collections.abc import Sequence

from alembic import op

revision: str = "0009_no_author_implications"
down_revision: str | None = "0008_media"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    of_either = (
        "SELECT tag.id FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
        "WHERE namespace.name IN ('author', 'category')"
    )
    op.execute(f"DELETE FROM tag_implication WHERE tag_id IN ({of_either}) OR implied_tag_id IN ({of_either})")


def downgrade() -> None:
    """0.4.0 works without them; which there were is not known any more."""
