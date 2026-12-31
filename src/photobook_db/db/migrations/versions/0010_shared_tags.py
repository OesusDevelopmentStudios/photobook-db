# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Authors and the category belong to the media, so that its variants share them. Variants that differ in them do not
stay together: those that agree with the first do, where one without authors, or without a category, agrees and gets the
others'; each of the rest becomes a media of its own."""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_shared_tags"
down_revision: str | None = "0009_no_author_implications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SHARED_NAMESPACES = ("author", "category")
SHARED_TAGS = (
    "SELECT tag.id FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
    "WHERE namespace.name IN ('author', 'category')"
)
# Of the origins the variants have a tag from, the first of these
STRONGEST = "min(CASE origin WHEN 'user' THEN 1 WHEN 'kept' THEN 2 WHEN 'owner' THEN 3 ELSE 4 END)"

Values = dict[str, set[int]]  # tag ids by namespace


def upgrade() -> None:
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
    _split_differing_variants()
    op.execute(
        "INSERT INTO media_tag (media_id, tag_id, origin) SELECT media_id, tag_id, "
        "CASE strongest WHEN 1 THEN 'user' WHEN 2 THEN 'kept' WHEN 3 THEN 'owner' ELSE 'auto' END "
        f"FROM (SELECT media_id, tag_id, {STRONGEST} AS strongest "
        "FROM item_tag JOIN media_item ON media_item.id = item_tag.item_id "
        f"WHERE tag_id IN ({SHARED_TAGS}) GROUP BY media_id, tag_id)"
    )
    op.execute(f"DELETE FROM item_tag WHERE tag_id IN ({SHARED_TAGS})")


def downgrade() -> None:
    """Each variant gets them; media that were split stay so."""
    op.execute(
        "INSERT INTO item_tag (item_id, tag_id, added_at, origin) "
        "SELECT media_item.id, tag_id, imported_at, origin "
        "FROM media_tag JOIN media_item ON media_item.media_id = media_tag.media_id"
    )
    op.drop_table("media_tag")


def _split_differing_variants() -> None:
    connection = op.get_bind()
    # Deleted ones last: they must not decide which of the others stay together
    variants = connection.exec_driver_sql(
        "SELECT media_id, id FROM media_item "
        "WHERE media_id IN (SELECT media_id FROM media_item GROUP BY media_id HAVING count(*) > 1) "
        "ORDER BY media_id, deletion_id IS NOT NULL, rank"
    ).all()
    values = _values_of_variants(connection)
    agreed: dict[int, Values] = {}
    leaving: dict[int, list[int]] = {}
    for media_id, item_id in variants:
        together = agreed.setdefault(media_id, {name: set() for name in SHARED_NAMESPACES})
        own = values.get(item_id, {})
        if any(own.get(name) and together[name] and own[name] != together[name] for name in SHARED_NAMESPACES):
            leaving.setdefault(media_id, []).append(item_id)
        else:
            for name, tag_ids in own.items():
                together[name] = tag_ids

    for media_id, item_ids in leaving.items():
        for item_id in item_ids:
            own_media = connection.exec_driver_sql(
                "INSERT INTO media (created_at) SELECT imported_at FROM media_item WHERE id = ?", (item_id,)
            ).lastrowid
            connection.exec_driver_sql(
                "UPDATE media_item SET media_id = ?, rank = 0 WHERE id = ?", (own_media, item_id)
            )

        # The first of those left has rank 0, whichever went
        connection.exec_driver_sql(
            "UPDATE media_item SET rank = rank - (SELECT min(rank) FROM media_item WHERE media_id = ?) "
            "WHERE media_id = ?",
            (media_id, media_id),
        )

    if leaving:
        logging.getLogger(__name__).warning(
            "Variants share their authors and category now: %d group(s) of variants that differ in them were split.",
            len(leaving),
        )


def _values_of_variants(connection: sa.Connection) -> dict[int, Values]:
    """Of the items that have variants, those with authors or a category"""
    values: dict[int, Values] = {}
    for item_id, namespace, tag_id in connection.exec_driver_sql(
        "SELECT item_tag.item_id, namespace.name, tag.id FROM media_item "
        "JOIN item_tag ON item_tag.item_id = media_item.id JOIN tag ON tag.id = item_tag.tag_id "
        "JOIN namespace ON namespace.id = tag.namespace_id WHERE namespace.name IN ('author', 'category') "
        "AND media_item.media_id IN (SELECT media_id FROM media_item GROUP BY media_id HAVING count(*) > 1)"
    ):
        values.setdefault(item_id, {}).setdefault(namespace, set()).add(tag_id)

    return values
