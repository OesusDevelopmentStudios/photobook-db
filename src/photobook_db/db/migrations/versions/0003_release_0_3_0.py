# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""From 0.2.0 to 0.3.0 in one step:
- an admin may allow a user to delete photos and videos; nobody may at first;
- deleting media hides them first: a deletion records who deleted what and when, and its media point to it;
- an album keeps its order: each album link gets a position, at first in 0.2's order (when each item was added, then
  its file name), 1024 apart;
- folder imports are gone, and their jobs with them: a queued one would only fail for want of a handler. Undoing
  this cannot bring them back;
- uploads refused for the file itself are kept a while, as warnings for the admins.
Undoing it brings deleted media back: without the column, nothing says they were deleted."""

from collections.abc import Sequence
from itertools import groupby

import sqlalchemy as sa
from alembic import op

revision: str = "0003_release_0_3_0"
down_revision: str | None = "0002_release_0_2_0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POSITION_STEP = 1024


def upgrade() -> None:
    op.add_column("user", sa.Column("may_delete_media", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.create_table(
        "deletion",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("media_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_deletion_user_id_user", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_deletion"),
    )
    with op.batch_alter_table("media") as media:
        media.add_column(sa.Column("deletion_id", sa.Integer(), nullable=True))
        media.create_foreign_key("fk_media_deletion_id_deletion", "deletion", ["deletion_id"], ["id"])
        media.create_index("ix_media_deletion_id", ["deletion_id"])

    op.add_column("media_tag", sa.Column("position", sa.Integer(), nullable=True))
    op.create_index("ix_media_tag_tag_id_position", "media_tag", ["tag_id", "position"])
    _number_album_links()

    op.get_bind().execute(sa.text("DELETE FROM job WHERE kind = 'folder_import'"))

    op.create_table(
        "import_failure",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("file_name", sa.String(), nullable=False),
        sa.Column("code", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("detail", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name="fk_import_failure_user_id_user", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_import_failure"),
    )


def downgrade() -> None:
    op.drop_table("import_failure")

    op.drop_index("ix_media_tag_tag_id_position", "media_tag")
    op.drop_column("media_tag", "position")

    with op.batch_alter_table("media") as media:
        media.drop_index("ix_media_deletion_id")
        media.drop_constraint("fk_media_deletion_id_deletion", type_="foreignkey")
        media.drop_column("deletion_id")
    op.drop_table("deletion")

    op.drop_column("user", "may_delete_media")


def _number_album_links() -> None:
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
