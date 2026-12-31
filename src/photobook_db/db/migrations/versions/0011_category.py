# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Categories are no longer tags but have a table of their own; a media has one at most, and the tagger's settings are
those of a category."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_category"
down_revision: str | None = "0010_shared_tags"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CATEGORY_NAMESPACE = "(SELECT id FROM namespace WHERE name = 'category')"
CATEGORY_TAGS = f"(SELECT id FROM tag WHERE namespace_id = {CATEGORY_NAMESPACE})"
SETTINGS = "SELECT {old}.name, mode, model FROM auto_tag_category JOIN {old} ON {old}.id = {column}"
TERMS = "SELECT {old}.name, kind, term FROM auto_tag_term JOIN {old} ON {old}.id = {column}"


def upgrade() -> None:
    op.create_table(
        "category",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_category"),
        sa.UniqueConstraint("name", name="uq_category_name"),
    )
    # In the order they were added, which is the order they are shown in
    op.execute(f"INSERT INTO category (name) SELECT name FROM tag WHERE id IN {CATEGORY_TAGS} ORDER BY id")
    _make_media_anew(
        [
            sa.Column("category_id", sa.Integer(), nullable=True),
            sa.ForeignKeyConstraint(["category_id"], ["category.id"], name="fk_media_category_id_category"),
        ],
        "id, created_at, category_id",
        "id, created_at, (SELECT category.id FROM media_tag JOIN tag ON tag.id = media_tag.tag_id "
        f"JOIN category ON category.name = tag.name WHERE media_id = media.id AND tag.id IN {CATEGORY_TAGS})",
    )
    op.create_index("ix_media_category_id", "media", ["category_id"])
    _make_settings_anew("tag", "category_tag_id", "category", "category_id", "SELECT id FROM category WHERE name = ?")
    # Foreign keys are off: nothing goes by itself
    op.execute(f"DELETE FROM auto_tag_block WHERE tag_id IN {CATEGORY_TAGS}")
    op.execute(f"DELETE FROM media_tag WHERE tag_id IN {CATEGORY_TAGS}")
    op.execute(f"DELETE FROM tag WHERE id IN {CATEGORY_TAGS}")


def downgrade() -> None:
    op.execute(
        f"INSERT INTO tag (namespace_id, name) SELECT {CATEGORY_NAMESPACE}, name FROM category ORDER BY category.id"
    )
    op.execute(
        "INSERT INTO media_tag (media_id, tag_id) SELECT media.id, tag.id FROM media "
        f"JOIN category ON category.id = category_id JOIN tag ON tag.name = category.name "
        f"WHERE tag.id IN {CATEGORY_TAGS}"
    )
    _make_settings_anew(
        "category", "category_id", "tag", "category_tag_id",
        f"SELECT id FROM tag WHERE name = ? AND id IN {CATEGORY_TAGS}",
    )
    _make_media_anew([], "id, created_at", "id, created_at")
    op.drop_table("category")


def _make_media_anew(definition: list[sa.schema.SchemaItem], columns: str, values: str) -> None:
    op.create_table(
        "media_new",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        *definition,
        sa.PrimaryKeyConstraint("id", name="pk_media"),
    )
    op.execute(f"INSERT INTO media_new ({columns}) SELECT {values} FROM media ORDER BY id")
    op.drop_table("media")
    op.rename_table("media_new", "media")


def _make_settings_anew(old: str, old_column: str, new: str, new_column: str, id_of_name: str) -> None:
    """The tagger's settings, of the categories in the table `new` in the place of `old`"""
    connection = op.get_bind()
    settings = connection.exec_driver_sql(SETTINGS.format(old=old, column=old_column)).all()
    terms = connection.exec_driver_sql(TERMS.format(old=old, column=old_column)).all()
    op.drop_table("auto_tag_term")
    op.drop_table("auto_tag_category")
    op.create_table(
        "auto_tag_category",
        sa.Column(new_column, sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=True),
        sa.CheckConstraint("mode IN ('off', 'learning', 'tagging')", name=op.f("ck_auto_tag_category_mode")),
        sa.CheckConstraint("model IN ('drawings', 'photos')", name=op.f("ck_auto_tag_category_model")),
        sa.ForeignKeyConstraint(
            [new_column], [f"{new}.id"], name=f"fk_auto_tag_category_{new_column}_{new}", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint(new_column, name="pk_auto_tag_category"),
    )
    op.create_table(
        "auto_tag_term",
        sa.Column(new_column, sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("term", sa.String(), nullable=False),
        sa.CheckConstraint("kind IN ('skip', 'never')", name=op.f("ck_auto_tag_term_kind")),
        sa.ForeignKeyConstraint(
            [new_column],
            [f"auto_tag_category.{new_column}"],
            name=f"fk_auto_tag_term_{new_column}_auto_tag_category",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        sa.PrimaryKeyConstraint(new_column, "kind", "term", name="pk_auto_tag_term"),
    )
    for name, mode, model in settings:
        connection.exec_driver_sql(
            f"INSERT INTO auto_tag_category ({new_column}, mode, model) VALUES (({id_of_name}), ?, ?)",
            (name, mode, model),
        )
    for name, kind, term in terms:
        connection.exec_driver_sql(
            f"INSERT INTO auto_tag_term ({new_column}, kind, term) VALUES (({id_of_name}), ?, ?)", (name, kind, term)
        )
