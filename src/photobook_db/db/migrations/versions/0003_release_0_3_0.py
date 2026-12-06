# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""From 0.2.0 to 0.3.0 in one step:
- an admin may allow a user to delete photos and videos; nobody may at first;
- deleting media hides them first: a deletion records who deleted what and when, and its media point to it;
- an album keeps its order: each album link gets a position, at first in 0.2's order (when each item was added, then
  its file name), 1024 apart;
- folder imports are gone, and their jobs with them: a queued one would only fail for want of a handler. Undoing
  this cannot bring them back;
- uploads refused for the file itself are kept a while, as warnings for the admins;
- a restriction is a tag or a pattern, no longer a search term: a term becomes the tags it names outside any '-', so
  that nobody sees more than before; a term naming none (only dates, or only an exception) goes, with a warning.
Undoing it brings deleted media back: without the column, nothing says they were deleted."""

import logging
import unicodedata
from collections.abc import Sequence
from itertools import groupby

import sqlalchemy as sa
from alembic import op

revision: str = "0003_release_0_3_0"
down_revision: str | None = "0002_release_0_2_0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POSITION_STEP = 1024
DATE_FIELDS = {"year", "month", "date"}
OPERATOR_CHARACTERS = ",|()"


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

    _restrictions_as_tags()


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


def _restrictions_as_tags() -> None:
    connection = op.get_bind()
    namespace_names = {name for (name,) in connection.execute(sa.text("SELECT name FROM namespace"))}
    users = connection.execute(sa.text(
        "SELECT user.id, user.username, user_restriction.term FROM user_restriction "
        "JOIN user ON user.id = user_restriction.user_id ORDER BY user.id"
    )).all()
    tags_of_users: dict[int, set[str]] = {}
    for user_id, username, term in users:
        tags = _positive_tags(term, namespace_names)
        if not tags:
            logging.getLogger(__name__).warning(
                "The restriction %r of %s names no tag to block; it is removed: check the user's list", term, username
            )

        tags_of_users.setdefault(user_id, set()).update(tags)

    connection.execute(sa.text("DELETE FROM user_restriction"))
    rows = [{"user_id": user_id, "term": tag} for user_id, tags in tags_of_users.items() for tag in sorted(tags)]
    if rows:
        connection.execute(sa.text("INSERT INTO user_restriction (user_id, term) VALUES (:user_id, :term)"), rows)


def _positive_tags(term: str, namespace_names: set[str]) -> set[str]:
    """The tags and patterns a 0.2 search term names outside any '-', as namespace:name, read as 0.2 read the term."""
    prefixes = namespace_names | DATE_FIELDS
    tags: set[str] = set()
    position = 0

    def consume(character: str) -> bool:
        nonlocal position
        if term[position:position + 1] == character:
            position += 1
            return True

        return False

    def prefix(namespace: str) -> str:
        nonlocal position
        end = position
        while end < len(term) and term[end] not in OPERATOR_CHARACTERS + ":*":
            end += 1

        name = term[position:end].lower()
        if term[end:end + 1] == ":" and name in prefixes:
            position = end + 1
            return name

        return namespace

    def or_expression(namespace: str, negated: bool) -> None:
        and_expression(namespace, negated)
        while consume("|"):
            and_expression(namespace, negated)

    def and_expression(namespace: str, negated: bool) -> None:
        operand(namespace, negated)
        while consume(","):
            operand(namespace, negated)

    def operand(namespace: str, negated: bool) -> None:
        nonlocal position
        negated ^= consume("-")
        namespace = prefix(namespace)
        if consume("("):
            or_expression(namespace, negated)
            consume(")")
            return

        start = position
        while position < len(term) and term[position] not in OPERATOR_CHARACTERS:
            position += 1

        value = term[start:position]
        if value and not negated and namespace not in DATE_FIELDS:
            tags.add(f"{namespace}:{unicodedata.normalize('NFC', value).lower()}")

    negated = consume("-")
    or_expression(prefix("general"), negated)
    return tags
