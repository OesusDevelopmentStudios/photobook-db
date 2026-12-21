# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Albums get a name beside their tag, and tags of their own from a vocabulary apart from the media's: category (one,
fixed values), general, meta (the server's) and copyright. Each album there is starts with its tag as its name,
vacation_2015 as "vacation 2015".
Undoing it forgets the names and the albums' tags; the album: tags stay."""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0009_albums"
down_revision: str | None = "0008_highest_rating"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# name, one tag per album, fixed values, users may change it
NAMESPACES = [
    ("category", True, True, True),
    ("general", False, False, True),
    ("meta", False, False, False),
    ("copyright", False, False, True),
]
CATEGORIES = ("comic", "friends_and_family", "portfolio")


def upgrade() -> None:
    op.create_table(
        "album",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_album_tag_id_tag", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_album"),
        sa.UniqueConstraint("tag_id", name="uq_album_tag_id"),
    )
    namespaces = op.create_table(
        "album_namespace",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=32), nullable=False),
        sa.Column("single_value", sa.Boolean(), nullable=False),
        sa.Column("is_builtin", sa.Boolean(), nullable=False),
        sa.Column("user_editable", sa.Boolean(), nullable=False),
        sa.Column("fixed_values", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_album_namespace"),
        sa.UniqueConstraint("name", name="uq_album_namespace_name"),
    )
    tags = op.create_table(
        "album_tag",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("namespace_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.ForeignKeyConstraint(
            ["namespace_id"], ["album_namespace.id"], name="fk_album_tag_namespace_id_album_namespace",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_album_tag"),
        sa.UniqueConstraint("namespace_id", "name", name="uq_album_tag_namespace_id_name"),
    )
    op.create_table(
        "album_tag_link",
        sa.Column("album_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["album_id"], ["album.id"], name="fk_album_tag_link_album_id_album", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tag_id"], ["album_tag.id"], name="fk_album_tag_link_tag_id_album_tag", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("album_id", "tag_id", name="pk_album_tag_link"),
    )
    op.create_index("ix_album_tag_link_tag_id", "album_tag_link", ["tag_id"])

    now = datetime.now(UTC).replace(tzinfo=None)
    op.bulk_insert(
        namespaces,
        [
            {
                "id": number, "name": name, "single_value": single, "fixed_values": fixed, "user_editable": editable,
                "is_builtin": True, "created_at": now,
            }
            for number, (name, single, fixed, editable) in enumerate(NAMESPACES, start=1)
        ],
    )
    op.bulk_insert(tags, [{"namespace_id": 1, "name": name} for name in CATEGORIES])
    op.get_bind().execute(
        sa.text(
            "INSERT INTO album (tag_id, name, created_at) SELECT tag.id, replace(tag.name, '_', ' '), "
            "coalesce((SELECT min(added_at) FROM media_tag WHERE tag_id = tag.id), :now) FROM tag "
            "JOIN namespace ON namespace.id = tag.namespace_id WHERE namespace.name = 'album' ORDER BY tag.id"
        ).bindparams(sa.bindparam("now", now, type_=sa.DateTime()))
    )


def downgrade() -> None:
    for table in ("album_tag_link", "album_tag", "album_namespace", "album"):
        op.drop_table(table)
