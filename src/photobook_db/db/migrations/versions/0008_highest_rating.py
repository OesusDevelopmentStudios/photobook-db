# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A user has a highest rating: that one and the more open ones are visible. It takes the place of restricted ratings: a
user restricted from some gets the rating just below the most open of them, so that nobody sees more. A user restricted
from the most open rating keeps those restrictions, as no rating is below it.
Undoing it restricts each user with a highest rating from the stricter ones."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_highest_rating"
down_revision: str | None = "0007_ratings_in_order"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PREFIX = "rating:"


def upgrade() -> None:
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
        terms = [term.removeprefix(PREFIX) for one, term in restricted if one == user_id]
        blocked = [place for place, (_id, name) in enumerate(ratings) if any(_matches(term, name) for term in terms)]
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


def downgrade() -> None:
    op.execute(
        "INSERT OR IGNORE INTO user_restriction (user_id, term) SELECT user.id, 'rating:' || stricter.name FROM user "
        "JOIN tag AS highest ON highest.id = user.max_rating_id JOIN tag AS stricter ON stricter.level > highest.level"
    )
    op.drop_column("user", "max_rating_id")


def _matches(term: str, name: str) -> bool:
    return name.startswith(term[:-1]) if term.endswith("*") else name == term
