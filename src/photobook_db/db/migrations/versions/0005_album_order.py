# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album keeps its order: each album link gets a position, at first in 0.2's order (when each media item was
added, then its file name), 1024 apart."""

from collections.abc import Sequence
from itertools import groupby

import sqlalchemy as sa
from alembic import op

revision: str = "0005_album_order"
down_revision: str | None = "0004_deletions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POSITION_STEP = 1024


def upgrade() -> None:
    op.add_column("media_tag", sa.Column("position", sa.Integer(), nullable=True))
    op.create_index("ix_media_tag_tag_id_position", "media_tag", ["tag_id", "position"])
    links = op.get_bind().execute(sa.text(
        "SELECT media_tag.tag_id, media_tag.media_id FROM media_tag "
        "JOIN tag ON tag.id = media_tag.tag_id JOIN namespace ON namespace.id = tag.namespace_id "
        "JOIN media ON media.id = media_tag.media_id "
        "WHERE namespace.name = 'album' "
        "ORDER BY media_tag.tag_id, media_tag.added_at, media.original_filename, media.id"
    )).all()
    positions = [
        {"tag_id": tag_id, "media_id": media_id, "position": POSITION_STEP * number}
        for tag_id, album in groupby(links, key=lambda link: link[0])
        for number, (_tag_id, media_id) in enumerate(album, start=1)
    ]
    if positions:
        op.get_bind().execute(
            sa.text("UPDATE media_tag SET position = :position WHERE tag_id = :tag_id AND media_id = :media_id"),
            positions,
        )


def downgrade() -> None:
    op.drop_index("ix_media_tag_tag_id_position", "media_tag")
    op.drop_column("media_tag", "position")
