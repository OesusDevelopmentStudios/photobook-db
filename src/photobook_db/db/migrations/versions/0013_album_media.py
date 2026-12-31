# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album holds whole media, so all variants of one, and its tag is no longer one of theirs. A media is in every album
one of its variants was in, at the first of their places there."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_album_media"
down_revision: str | None = "0012_author"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ALBUM_NAMESPACE = "(SELECT id FROM namespace WHERE name = 'album')"
ALBUM_TAGS = f"(SELECT id FROM tag WHERE namespace_id = {ALBUM_NAMESPACE})"


def upgrade() -> None:
    op.create_table(
        "album_media",
        sa.Column("album_id", sa.Integer(), nullable=False),
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["album_id"], ["album.id"], name="fk_album_media_album_id_album", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["media_id"], ["media.id"], name="fk_album_media_media_id_media", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("album_id", "media_id", name="pk_album_media"),
    )
    op.create_index("ix_album_media_media_id", "album_media", ["media_id"])
    op.create_index("ix_album_media_album_id_position", "album_media", ["album_id", "position"])
    op.execute(
        "INSERT INTO album_media (album_id, media_id, position, added_at) "
        "SELECT album.id, media_item.media_id, coalesce(min(position), 0), max(added_at) FROM item_tag "
        "JOIN album ON album.tag_id = item_tag.tag_id JOIN media_item ON media_item.id = item_tag.item_id "
        "GROUP BY album.id, media_item.media_id"
    )
    # Foreign keys are off: nothing goes by itself
    op.execute(f"DELETE FROM item_tag WHERE tag_id IN {ALBUM_TAGS}")
    op.execute(f"DELETE FROM auto_tag_block WHERE tag_id IN {ALBUM_TAGS}")
    op.execute(f"DELETE FROM tag_implication WHERE tag_id IN {ALBUM_TAGS} OR implied_tag_id IN {ALBUM_TAGS}")
    op.drop_index("ix_item_tag_tag_id_position", "item_tag")
    op.drop_column("item_tag", "position")
    _make_album_anew(
        [sa.Column("tag", sa.String(length=100), nullable=False), sa.UniqueConstraint("tag", name="uq_album_tag")],
        "tag", "(SELECT tag.name FROM tag WHERE tag.id = tag_id)",
    )
    op.execute(f"DELETE FROM tag WHERE id IN {ALBUM_TAGS}")


def downgrade() -> None:
    """Every variant is in the media's albums, at the same place."""
    op.execute(f"INSERT INTO tag (namespace_id, name) SELECT {ALBUM_NAMESPACE}, tag FROM album ORDER BY id")
    _make_album_anew(
        [
            sa.Column("tag_id", sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_album_tag_id_tag", ondelete="CASCADE"),
            sa.UniqueConstraint("tag_id", name="uq_album_tag_id"),
        ],
        "tag_id", f"(SELECT tag.id FROM tag WHERE tag.name = album.tag AND tag.id IN {ALBUM_TAGS})",
    )
    op.add_column("item_tag", sa.Column("position", sa.Integer(), nullable=True))
    op.create_index("ix_item_tag_tag_id_position", "item_tag", ["tag_id", "position"])
    op.execute(
        "INSERT INTO item_tag (item_id, tag_id, added_at, position) "
        "SELECT media_item.id, album.tag_id, added_at, position FROM album_media "
        "JOIN album ON album.id = album_id JOIN media_item ON media_item.media_id = album_media.media_id"
    )
    op.drop_table("album_media")


def _make_album_anew(definition: list[sa.schema.SchemaItem], column: str, value: str) -> None:
    op.create_table(
        "album_new",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("rating_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        *definition,
        sa.ForeignKeyConstraint(["rating_id"], ["tag.id"], name="fk_album_rating_id_tag"),
        sa.PrimaryKeyConstraint("id", name="pk_album"),
    )
    op.execute(
        f"INSERT INTO album_new (id, name, rating_id, created_at, {column}) "
        f"SELECT id, name, rating_id, created_at, {value} FROM album ORDER BY id"
    )
    op.drop_table("album")
    op.rename_table("album_new", "album")
