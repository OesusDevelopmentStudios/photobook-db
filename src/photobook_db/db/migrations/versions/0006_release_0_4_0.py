# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""From 0.3.3 to 0.4.0 in one step:
- the hidden filters go: only apps before 0.3.2 used them, and 0.4 takes none of those;
- ratings get an order, the most open first: public, private, then the admin's own in the order they were added. Every
  item has a rating: those without get a new one, unrated, the most open of all, as everybody saw them. Ratings are
  nobody's but a human's: the tagger's become ordinary ones, and its blocks of them go. If the path template names the
  rating, a job moves the files;
- a user has a highest rating, in the place of restricted ratings: the one just below the most open of them, so that
  nobody sees more. A user restricted from the most open rating keeps those restrictions if no rating is below it;
- albums get a name (vacation_2015 becomes "vacation 2015"), a rating, and tags of their own from a vocabulary apart
  from the media's;
- users set copyright tags too: one that follows from the other tags' owners, as every one did so far, has the origin
  "owner";
- every item has the meta: tag of the year it was taken in, e.g. meta:2015;
- the camera and the software an image's file names: a job reads those of the images stored before;
- deletions that need not wait, variants, and pairs that are no duplicates.
Undoing it forgets all that, but keeps the ratings the items got, unrated too; copyright tags set by hand go, and a
highest rating becomes restrictions from the stricter ones."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0006_release_0_4_0"
down_revision: str | None = "0005_release_0_3_3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RATINGS = "SELECT id FROM tag WHERE namespace_id = (SELECT id FROM namespace WHERE name = 'rating')"
COPYRIGHT_TAGS = "SELECT id FROM tag WHERE namespace_id = (SELECT id FROM namespace WHERE name = 'copyright')"
META = "(SELECT id FROM namespace WHERE name = 'meta')"
YEAR = "strftime('%Y', media.taken_at)"
YEAR_TAGS = f"SELECT id FROM tag WHERE namespace_id = {META} AND name GLOB '[0-9][0-9][0-9][0-9]'"

# name, one tag per album, fixed values, users may change it
ALBUM_NAMESPACES = [
    ("category", True, True, True),
    ("general", False, False, True),
    ("meta", False, False, False),
    ("copyright", False, False, True),
]
ALBUM_CATEGORIES = ("comic", "friends_and_family", "portfolio")

NEW_MEDIA_COLUMNS = {
    "camera_make": sa.String, "camera_model": sa.String, "software": sa.String,
    "variant_group": sa.Integer, "variant_rank": sa.Integer,
}
VARIANTS_INDEX = "ix_media_variant_group_variant_rank"


def upgrade() -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    op.drop_table("user_pref")
    op.add_column("deletion", sa.Column("delete_now", sa.Boolean(), nullable=False, server_default=sa.false()))
    for name, column_type in NEW_MEDIA_COLUMNS.items():
        op.add_column("media", sa.Column(name, column_type(), nullable=True))

    op.create_index(VARIANTS_INDEX, "media", ["variant_group", "variant_rank"])
    _create_not_duplicate()

    unrated_id = _order_ratings_and_rate_every_item(now)
    _turn_restricted_ratings_into_a_highest_one(unrated_id)
    _give_albums_names_and_tags(now)

    _allow_origins("'user', 'auto', 'kept', 'owner'")
    op.execute(f"UPDATE media_tag SET origin = 'owner' WHERE tag_id IN ({COPYRIGHT_TAGS})")
    op.execute("UPDATE namespace SET user_editable = 1 WHERE name = 'copyright'")

    op.execute(f"INSERT INTO tag (namespace_id, name) SELECT DISTINCT {META}, {YEAR} FROM media")
    op.execute(
        "INSERT INTO media_tag (media_id, tag_id, added_at, origin) "
        "SELECT media.id, tag.id, media.imported_at, 'user' FROM media "
        f"JOIN tag ON tag.namespace_id = {META} AND tag.name = {YEAR}"
    )
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM media WHERE media_kind = 'image')")):
        _queue_job("camera_info", now)


def downgrade() -> None:
    op.execute("DELETE FROM job WHERE kind = 'camera_info'")
    op.execute(f"DELETE FROM media_tag WHERE tag_id IN ({YEAR_TAGS})")
    op.execute(f"DELETE FROM tag WHERE id IN ({YEAR_TAGS})")

    op.execute(f"DELETE FROM media_tag WHERE tag_id IN ({COPYRIGHT_TAGS}) AND origin != 'owner'")
    op.execute(f"UPDATE media_tag SET origin = 'user' WHERE tag_id IN ({COPYRIGHT_TAGS})")
    op.execute("UPDATE namespace SET user_editable = 0 WHERE name = 'copyright'")
    _allow_origins("'user', 'auto', 'kept'")

    for table in ("album_tag_link", "album_tag", "album_namespace", "album", "not_duplicate"):
        op.drop_table(table)

    op.execute(
        "INSERT OR IGNORE INTO user_restriction (user_id, term) SELECT user.id, 'rating:' || stricter.name FROM user "
        "JOIN tag AS highest ON highest.id = user.max_rating_id JOIN tag AS stricter ON stricter.level > highest.level"
    )
    op.drop_column("user", "max_rating_id")
    op.drop_column("tag", "level")

    op.drop_index(VARIANTS_INDEX, "media")
    for name in NEW_MEDIA_COLUMNS:
        op.drop_column("media", name)

    op.drop_column("deletion", "delete_now")
    op.create_table(
        "user_pref",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("hidden_filters", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_user_pref_user_id_user", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name="pk_user_pref"),
    )


def _order_ratings_and_rate_every_item(now: datetime) -> int | None:
    """Gives the id of the rating made for the items without one; None if every item had one."""
    op.add_column("tag", sa.Column("level", sa.Integer(), nullable=True))
    connection = op.get_bind()
    order = "ORDER BY CASE name WHEN 'public' THEN 0 WHEN 'private' THEN 1 ELSE 2 END, id"
    rating_ids = list(connection.scalars(sa.text(f"{RATINGS} {order}")))
    without_rating = f"NOT EXISTS (SELECT 1 FROM media_tag WHERE media_id = media.id AND tag_id IN ({RATINGS}))"
    unrated_id = None
    if connection.scalar(sa.text(f"SELECT EXISTS (SELECT 1 FROM media WHERE {without_rating})")):
        unrated_id = _add_rating(_free_rating_name("unrated"))
        rating_ids.insert(0, unrated_id)
    elif not rating_ids:  # an admin deleted them all
        rating_ids.append(_add_rating("public"))

    for level, rating_id in enumerate(rating_ids):
        connection.execute(sa.text("UPDATE tag SET level = :level WHERE id = :id"), {"level": level, "id": rating_id})

    connection.execute(sa.text(f"UPDATE media_tag SET origin = 'user' WHERE tag_id IN ({RATINGS})"))
    connection.execute(sa.text(f"DELETE FROM auto_tag_block WHERE tag_id IN ({RATINGS})"))
    if unrated_id is None:
        return None

    connection.execute(
        sa.text(
            "INSERT INTO media_tag (media_id, tag_id, added_at, origin) "
            f"SELECT id, :rating, :now, 'user' FROM media WHERE {without_rating}"
        ).bindparams(sa.bindparam("now", type_=sa.DateTime())),
        {"rating": unrated_id, "now": now},
    )
    path_template = connection.scalar(sa.text("SELECT value FROM setting WHERE key = 'path_template'"))
    if path_template is not None and "{rating}" in json.loads(path_template):
        _queue_job("relayout", now)

    return unrated_id


def _free_rating_name(name: str) -> str:
    """Not one of the admin's own: its items would mix with the unrated ones, and users may be restricted from it."""
    taken = set(op.get_bind().scalars(sa.text(f"SELECT name FROM tag WHERE id IN ({RATINGS})")))
    free_name = name
    number = 2
    while free_name in taken:
        free_name = f"{name}_{number}"
        number += 1

    return free_name


def _add_rating(name: str) -> int:
    return op.get_bind().scalar(
        sa.text(
            "INSERT INTO tag (namespace_id, name) SELECT id, :name FROM namespace WHERE name = 'rating' RETURNING id"
        ),
        {"name": name},
    )


def _turn_restricted_ratings_into_a_highest_one(unrated_id: int | None) -> None:
    # SQLite's own ALTER TABLE: no copy of the table; the constraint belongs to the column, so it goes with it
    op.execute(
        "ALTER TABLE user ADD COLUMN max_rating_id INTEGER CONSTRAINT fk_user_max_rating_id_tag REFERENCES tag (id)"
    )
    connection = op.get_bind()
    ratings = connection.execute(sa.text("SELECT id, name FROM tag WHERE level IS NOT NULL ORDER BY level")).all()
    restricted = connection.execute(
        sa.text("SELECT user_id, term FROM user_restriction WHERE term LIKE 'rating:%'")
    ).all()
    for user_id in {user_id for user_id, _term in restricted}:
        terms = [term.removeprefix("rating:") for one, term in restricted if one == user_id]
        blocked = [  # never unrated: these restrictions did not hide its items, not even rating:*
            place for place, (rating_id, name) in enumerate(ratings)
            if rating_id != unrated_id and any(_matches(term, name) for term in terms)
        ]
        if blocked and blocked[0] == 0:
            continue

        highest = blocked[0] - 1 if blocked else -1  # none yet: a rating added later is not for this user
        connection.execute(
            sa.text("UPDATE user SET max_rating_id = :rating WHERE id = :user"),
            {"rating": ratings[highest][0], "user": user_id},
        )
        connection.execute(
            sa.text("DELETE FROM user_restriction WHERE user_id = :user AND term LIKE 'rating:%'"), {"user": user_id}
        )


def _matches(term: str, name: str) -> bool:
    return name.startswith(term[:-1]) if term.endswith("*") else name == term


def _give_albums_names_and_tags(now: datetime) -> None:
    op.create_table(
        "album",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("rating_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name="fk_album_tag_id_tag", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rating_id"], ["tag.id"], name="fk_album_rating_id_tag"),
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

    op.bulk_insert(
        namespaces,
        [
            {
                "id": number, "name": name, "single_value": single, "fixed_values": fixed, "user_editable": editable,
                "is_builtin": True, "created_at": now,
            }
            for number, (name, single, fixed, editable) in enumerate(ALBUM_NAMESPACES, start=1)
        ],
    )
    op.bulk_insert(tags, [{"namespace_id": 1, "name": name} for name in ALBUM_CATEGORIES])
    op.get_bind().execute(
        sa.text(
            "INSERT INTO album (tag_id, name, created_at) SELECT tag.id, replace(tag.name, '_', ' '), "
            "coalesce((SELECT min(added_at) FROM media_tag WHERE tag_id = tag.id), :now) FROM tag "
            "JOIN namespace ON namespace.id = tag.namespace_id WHERE namespace.name = 'album' ORDER BY tag.id"
        ).bindparams(sa.bindparam("now", now, type_=sa.DateTime()))
    )


def _create_not_duplicate() -> None:
    op.create_table(
        "not_duplicate",
        sa.Column("first_id", sa.Integer(), nullable=False),
        sa.Column("second_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("first_id < second_id", name="ck_not_duplicate_order"),
        sa.ForeignKeyConstraint(
            ["first_id"], ["media.id"], name="fk_not_duplicate_first_id_media", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["second_id"], ["media.id"], name="fk_not_duplicate_second_id_media", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("first_id", "second_id", name="pk_not_duplicate"),
    )
    op.create_index("ix_not_duplicate_second_id", "not_duplicate", ["second_id"])


def _allow_origins(origins: str) -> None:
    """SQLite cannot change a constraint, so the column is made again: quicker than a copy of the whole table."""
    op.execute(
        "ALTER TABLE media_tag ADD COLUMN new_origin VARCHAR DEFAULT 'user' NOT NULL "
        f"CONSTRAINT ck_media_tag_origin CHECK (new_origin IN ({origins}))"
    )
    op.execute("UPDATE media_tag SET new_origin = origin WHERE origin != 'user'")
    op.execute("ALTER TABLE media_tag DROP COLUMN origin")
    op.execute("ALTER TABLE media_tag RENAME COLUMN new_origin TO origin")


def _queue_job(kind: str, now: datetime) -> None:
    op.get_bind().execute(
        sa.text(
            "INSERT INTO job (kind, status, params, progress_done, created_at) VALUES (:kind, 'queued', '{}', 0, :now)"
        ).bindparams(sa.bindparam("now", type_=sa.DateTime())),
        {"kind": kind, "now": now},
    )
