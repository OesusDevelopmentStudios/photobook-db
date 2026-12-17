# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""From 0.3.1 to 0.3.2 in one step:
- a tag may have an owner, a tag of the new built-in namespace "copyright": hero@sample_studio is another tag than
  hero, or hero@another_studio. A namespace of an admin's already called "copyright" becomes "old_copyright", also in
  restrictions, hidden filters and the path template;
- '@' now separates a tag's name from its owner. A name with one '@' between two names, in a namespace whose tags may
  have an owner, is split into the name and its owner; any other '@' becomes '_' (merged into the tag of that name, if
  there is one);
- an item with an owned tag also has its owner's copyright tag;
- restrictions and hidden filters follow the changed names. A restriction pattern with an '@' is cut there
  (album:trip@* becomes album:trip*), so that nobody sees more than before; a restriction naming no tag yet keeps the
  form of an owned tag where one is allowed;
- a tag may imply others, as the admin sets them: an item with the tag (house) also gets those (building). There are
  none at first.
Undoing it joins each owner to its tag's name again (hero@sample_studio) and removes the copyright namespace; an '_'
that replaced an '@' stays. It forgets the implications; the tags they gave stay, as ordinary tags."""

import json
import re
import unicodedata
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0004_release_0_3_2"
down_revision: str | None = "0003_release_0_3_0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COPYRIGHT_NAMESPACE = "copyright"
OLD_COPYRIGHT_NAMESPACE = "old_copyright"
# Their tags have no owner: albums are named by users, meta tags describe the file, copyright tags are owners
WITHOUT_OWNERS = {"album", "meta", COPYRIGHT_NAMESPACE}
GENERAL_NAMESPACE = "general"
OPERATOR_CHARACTERS = ",|()"


def upgrade() -> None:
    _rename_namespace(COPYRIGHT_NAMESPACE, OLD_COPYRIGHT_NAMESPACE)
    op.get_bind().execute(
        sa.text(
            "INSERT INTO namespace (name, single_value, is_builtin, user_editable, fixed_values, created_at) "
            "VALUES (:name, 0, 1, 0, 0, :now)"
        ).bindparams(sa.bindparam("now", type_=sa.DateTime())),  # stored as the models store it
        {"name": COPYRIGHT_NAMESPACE, "now": datetime.now(UTC).replace(tzinfo=None)},
    )

    with op.batch_alter_table("tag") as tag:
        tag.drop_constraint("uq_tag_namespace_id_name", type_="unique")
        tag.add_column(sa.Column("owner_id", sa.Integer(), nullable=True))
        tag.create_foreign_key("fk_tag_owner_id_tag", "tag", ["owner_id"], ["id"])
    op.create_index(
        "ix_tag_namespace_id_name_owner_id",
        "tag",
        ["namespace_id", "name", sa.text("ifnull(owner_id, 0)")],
        unique=True,
    )

    renamed = _tags_without_at_signs()
    _add_owners_to_items()
    _rewrite_restrictions(renamed)
    _rewrite_hidden_filters(renamed)

    op.create_table(
        "tag_implication",
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("implied_tag_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_tag_implication_tag_id_tag", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["implied_tag_id"], ["tag.id"], name="fk_tag_implication_implied_tag_id_tag", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("tag_id", "implied_tag_id", name="pk_tag_implication"),
    )
    op.create_index("ix_tag_implication_implied_tag_id", "tag_implication", ["implied_tag_id"])


def downgrade() -> None:
    op.drop_index("ix_tag_implication_implied_tag_id", "tag_implication")
    op.drop_table("tag_implication")

    connection = op.get_bind()
    connection.execute(sa.text(
        "UPDATE tag SET name = tag.name || '@' || owner.name, owner_id = NULL "
        "FROM tag AS owner WHERE owner.id = tag.owner_id"
    ))
    copyright_tags = (
        "SELECT tag.id FROM tag JOIN namespace ON namespace.id = tag.namespace_id WHERE namespace.name = :copyright"
    )
    names = {"copyright": COPYRIGHT_NAMESPACE}
    connection.execute(sa.text(f"DELETE FROM media_tag WHERE tag_id IN ({copyright_tags})"), names)
    connection.execute(sa.text(f"DELETE FROM tag WHERE id IN ({copyright_tags})"), names)
    connection.execute(sa.text("DELETE FROM namespace WHERE name = :copyright"), names)

    op.drop_index("ix_tag_namespace_id_name_owner_id", "tag")
    with op.batch_alter_table("tag") as tag:
        tag.drop_constraint("fk_tag_owner_id_tag", type_="foreignkey")
        tag.drop_column("owner_id")
        tag.create_unique_constraint("uq_tag_namespace_id_name", ["namespace_id", "name"])

    _rename_namespace(OLD_COPYRIGHT_NAMESPACE, COPYRIGHT_NAMESPACE)


def _rename_namespace(old_name: str, new_name: str) -> None:
    """With everything that names it: a restriction left behind would block nothing."""
    connection = op.get_bind()
    names = {"old": old_name, "new": new_name}
    if connection.execute(sa.text("UPDATE namespace SET name = :new WHERE name = :old"), names).rowcount == 0:
        return

    connection.execute(
        sa.text(
            "UPDATE OR REPLACE user_restriction SET term = :new || substr(term, length(:old) + 1) "
            "WHERE substr(term, 1, length(:old) + 1) = :old || ':'"
        ),
        names,
    )
    connection.execute(
        sa.text(
            "UPDATE setting SET value = replace(value, '{' || :old || '}', '{' || :new || '}') "
            "WHERE key = 'path_template'"
        ),
        names,
    )
    prefix = re.compile(f"(^|[{re.escape(OPERATOR_CHARACTERS)}])(-?){old_name}:", re.IGNORECASE)
    _change_hidden_filters(lambda term: prefix.sub(rf"\1\2{new_name}:", term))


def _namespaces() -> dict[str, tuple[int, bool]]:
    """(id, whether its tags may have an owner) by name"""
    rows = op.get_bind().execute(sa.text("SELECT id, name, fixed_values FROM namespace"))
    return {
        name: (namespace_id, name not in WITHOUT_OWNERS and not fixed_values)
        for namespace_id, name, fixed_values in rows
    }


def _owned(namespace: str, name: str, namespaces: dict[str, tuple[int, bool]]) -> tuple[str, str] | None:
    """(name, owner) if the name reads as an owned tag now. The other rules held for the whole name already."""
    tag_name, _at, owner = name.partition("@")
    valid = all(part not in ("", ".", "..") and "@" not in part for part in (tag_name, owner))
    return (tag_name, owner) if namespaces[namespace][1] and valid and not owner.startswith("-") else None


def _tags_without_at_signs() -> dict[tuple[str, str], str]:
    """Splits or renames every tag with an '@'. Returns the new text of each, as namespace:name[@owner], by its
    old (namespace, name)."""
    connection = op.get_bind()
    namespaces = _namespaces()
    tags = connection.execute(sa.text(
        "SELECT tag.id, namespace.name, tag.name FROM tag JOIN namespace ON namespace.id = tag.namespace_id "
        "WHERE tag.name LIKE '%@%' ORDER BY tag.id"
    )).all()
    renamed: dict[tuple[str, str], str] = {}
    for tag_id, namespace, name in tags:
        owned = _owned(namespace, name, namespaces)
        if owned is not None:
            tag_name, owner = owned
            connection.execute(
                sa.text("UPDATE tag SET name = :name, owner_id = :owner_id WHERE id = :id"),
                {"name": tag_name, "owner_id": _copyright_tag_id(owner, namespaces[COPYRIGHT_NAMESPACE][0]),
                 "id": tag_id},
            )
            renamed[namespace, name] = f"{namespace}:{name}"
        else:
            new_name = name.replace("@", "_")
            _rename_or_merge(tag_id, namespaces[namespace][0], new_name, is_album=namespace == "album")
            renamed[namespace, name] = f"{namespace}:{new_name}"

    return renamed


def _copyright_tag_id(owner: str, copyright_namespace_id: int) -> int:
    connection = op.get_bind()
    found = connection.execute(
        sa.text("SELECT id FROM tag WHERE namespace_id = :namespace_id AND name = :name"),
        {"namespace_id": copyright_namespace_id, "name": owner},
    ).scalar()
    if found is not None:
        return found

    return connection.execute(
        sa.text("INSERT INTO tag (namespace_id, name) VALUES (:namespace_id, :name) RETURNING id"),
        {"namespace_id": copyright_namespace_id, "name": owner},
    ).scalar_one()


def _rename_or_merge(tag_id: int, namespace_id: int, new_name: str, is_album: bool) -> None:
    """A merged album's items follow the other album's, in their own order."""
    connection = op.get_bind()
    existing = connection.execute(
        sa.text("SELECT id FROM tag WHERE namespace_id = :namespace_id AND name = :name AND owner_id IS NULL"),
        {"namespace_id": namespace_id, "name": new_name},
    ).scalar()
    if existing is None:
        connection.execute(sa.text("UPDATE tag SET name = :name WHERE id = :id"), {"name": new_name, "id": tag_id})
        return

    offset = 0
    if is_album:
        offset = connection.execute(
            sa.text("SELECT ifnull(max(position), 0) FROM media_tag WHERE tag_id = :id"), {"id": existing}
        ).scalar_one()
    connection.execute(
        sa.text(
            "UPDATE media_tag SET tag_id = :existing, position = position + :offset WHERE tag_id = :id "
            "AND media_id NOT IN (SELECT media_id FROM media_tag WHERE tag_id = :existing)"
        ),
        {"existing": existing, "offset": offset, "id": tag_id},
    )
    connection.execute(sa.text("DELETE FROM media_tag WHERE tag_id = :id"), {"id": tag_id})
    connection.execute(sa.text("DELETE FROM tag WHERE id = :id"), {"id": tag_id})


def _add_owners_to_items() -> None:
    op.get_bind().execute(sa.text(
        "INSERT INTO media_tag (media_id, tag_id, added_at) "
        "SELECT media_tag.media_id, tag.owner_id, min(media_tag.added_at) FROM media_tag "
        "JOIN tag ON tag.id = media_tag.tag_id WHERE tag.owner_id IS NOT NULL "
        "GROUP BY media_tag.media_id, tag.owner_id"
    ))


def _rewrite_restrictions(renamed: dict[tuple[str, str], str]) -> None:
    """Each is namespace:name or namespace:prefix* since 0.3.0. One naming no tag keeps an owned tag's form, which
    blocks that tag once it exists."""
    connection = op.get_bind()
    namespaces = _namespaces()
    restrictions = connection.execute(
        sa.text("SELECT user_id, term FROM user_restriction WHERE term LIKE '%@%'")
    ).all()
    for user_id, term in restrictions:
        namespace, _colon, name = term.partition(":")
        if name.endswith("*"):
            new_term = f"{namespace}:{name.partition('@')[0]}*"
        elif (namespace, name) in renamed:
            new_term = renamed[namespace, name]
        elif namespace in namespaces and _owned(namespace, name, namespaces) is not None:
            new_term = term
        else:
            new_term = f"{namespace}:{name.replace('@', '_')}"

        connection.execute(
            sa.text("DELETE FROM user_restriction WHERE user_id = :user_id AND term = :term"),
            {"user_id": user_id, "term": term},
        )
        connection.execute(
            sa.text("INSERT OR IGNORE INTO user_restriction (user_id, term) VALUES (:user_id, :term)"),
            {"user_id": user_id, "term": new_term},
        )


def _rewrite_hidden_filters(renamed: dict[tuple[str, str], str]) -> None:
    namespace_names = {name for (name,) in op.get_bind().execute(sa.text("SELECT name FROM namespace"))}
    _change_hidden_filters(lambda term: _filter_without_at_signs(term, renamed, namespace_names))


def _change_hidden_filters(changed: Callable[[str], str]) -> None:
    connection = op.get_bind()
    for user_id, stored in connection.execute(sa.text("SELECT user_id, hidden_filters FROM user_pref")).all():
        filters = json.loads(stored)
        new_filters = list(dict.fromkeys(changed(term) for term in filters))
        if new_filters != filters:
            connection.execute(
                sa.text("UPDATE user_pref SET hidden_filters = :filters WHERE user_id = :user_id"),
                {"filters": json.dumps(new_filters), "user_id": user_id},
            )


def _filter_without_at_signs(term: str, renamed: dict[tuple[str, str], str], namespace_names: set[str]) -> str:
    """A search term: each value naming a split tag stays, read with its own namespace (one a group gives it is not
    seen: that value loses its '@' as any other does, which keeps the term valid)."""
    pieces = re.split(f"([{re.escape(OPERATOR_CHARACTERS)}])", term)
    return "".join(_value_without_at_signs(piece, renamed, namespace_names) for piece in pieces)


def _value_without_at_signs(piece: str, renamed: dict[tuple[str, str], str], namespace_names: set[str]) -> str:
    value = piece.lstrip("-")
    if "@" not in value or "@" in renamed.get(_tag_of(value, namespace_names), ""):
        return piece

    return piece.replace("@", "_")


def _tag_of(value: str, namespace_names: set[str]) -> tuple[str, str]:
    """(namespace, name) as a search reads a value: without a known namespace, the whole value is a name."""
    prefix, colon, name = value.partition(":")
    if not colon or prefix.lower() not in namespace_names:
        prefix, name = GENERAL_NAMESPACE, value

    return prefix.lower(), unicodedata.normalize("NFC", name).lower()
