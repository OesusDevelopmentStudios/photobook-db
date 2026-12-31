# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Authors are no longer tags but have a table of their own. A name is one author: those that differed only in their
owner become one. The media keep the copyright tags of these owners."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_author"
down_revision: str | None = "0011_category"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AUTHOR_NAMESPACE = "(SELECT id FROM namespace WHERE name = 'author')"
AUTHOR_TAGS = f"(SELECT id FROM tag WHERE namespace_id = {AUTHOR_NAMESPACE})"


def upgrade() -> None:
    op.create_table(
        "author",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_author"),
        sa.UniqueConstraint("name", name="uq_author_name"),
    )
    op.create_table(
        "media_author",
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["media_id"], ["media.id"], name="fk_media_author_media_id_media", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["author.id"], name="fk_media_author_author_id_author"),
        sa.PrimaryKeyConstraint("media_id", "author_id", name="pk_media_author"),
    )
    op.create_index("ix_media_author_author_id_media_id", "media_author", ["author_id", "media_id"])
    op.execute(
        f"INSERT INTO author (name) SELECT name FROM tag WHERE id IN {AUTHOR_TAGS} GROUP BY name ORDER BY min(id)"
    )
    op.execute(
        "INSERT INTO media_author (media_id, author_id) SELECT DISTINCT media_id, author.id FROM media_tag "
        "JOIN tag ON tag.id = tag_id JOIN author ON author.name = tag.name"
    )
    _keep_copyright_tags_of_owners()
    # In a term nothing but an owner follows an "@"
    _rewrite_terms("user_restriction", "user_id")
    _rewrite_terms("auto_tag_term", "category_id, kind")
    # Foreign keys are off: nothing goes by itself
    op.execute(f"DELETE FROM auto_tag_block WHERE tag_id IN {AUTHOR_TAGS}")
    op.drop_table("media_tag")
    op.execute(f"DELETE FROM tag WHERE id IN {AUTHOR_TAGS}")


def downgrade() -> None:
    """Without the owners authors had: which there were is not known any more."""
    op.create_table(
        "media_tag",
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False, server_default="user"),
        sa.CheckConstraint("origin IN ('user', 'auto', 'kept', 'owner')", name=op.f("ck_media_tag_origin")),
        sa.ForeignKeyConstraint(["media_id"], ["media.id"], name="fk_media_tag_media_id_media", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_media_tag_tag_id_tag"),
        sa.PrimaryKeyConstraint("media_id", "tag_id", name="pk_media_tag"),
    )
    op.create_index("ix_media_tag_tag_id_media_id", "media_tag", ["tag_id", "media_id"])
    op.execute(f"INSERT INTO tag (namespace_id, name) SELECT {AUTHOR_NAMESPACE}, name FROM author ORDER BY author.id")
    op.execute(
        "INSERT INTO media_tag (media_id, tag_id) SELECT media_id, tag.id FROM media_author "
        f"JOIN author ON author.id = author_id JOIN tag ON tag.name = author.name WHERE tag.id IN {AUTHOR_TAGS}"
    )
    op.drop_table("media_author")
    op.drop_table("author")


def _keep_copyright_tags_of_owners() -> None:
    """They followed from the author's owner and would go with the next change; now they are as if set by hand."""
    op.execute(
        "UPDATE item_tag SET origin = 'user' WHERE origin = 'owner' AND EXISTS ("
        "SELECT 1 FROM media_item JOIN media_tag ON media_tag.media_id = media_item.media_id "
        "JOIN tag AS author ON author.id = media_tag.tag_id JOIN tag AS owner ON owner.id = author.owner_id "
        "WHERE media_item.id = item_tag.item_id AND item_tag.tag_id IN (owner.id, owner.owner_id))"
    )


def _rewrite_terms(table: str, key: str) -> None:
    """author:x@y → author:x, which hides more, never less"""
    of_owned = "term LIKE 'author:%@%'"
    op.execute(
        f"INSERT OR IGNORE INTO {table} ({key}, term) "
        f"SELECT {key}, substr(term, 1, instr(term, '@') - 1) FROM {table} WHERE {of_owned}"
    )
    op.execute(f"DELETE FROM {table} WHERE {of_owned}")
