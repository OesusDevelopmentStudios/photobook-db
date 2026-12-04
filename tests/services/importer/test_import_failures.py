# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import timedelta

import pytest
from sqlalchemy import update

from photobook_db.db import Database
from photobook_db.db.models import ImportFailure
from photobook_db.services.auth import AuthService
from photobook_db.services.importer import ImportFailures, file_too_large
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

UNSUPPORTED = Problem(415, "unsupported_media_type", "Not a supported image", "The image data is damaged.")


@pytest.fixture
def failures(database: Database) -> ImportFailures:
    return ImportFailures(database)


@pytest.fixture
def user_id(database: Database) -> int:
    return AuthService(database).create_user("sample_user", "a-long-password").id


def file_names(failures: ImportFailures) -> list[str]:
    return [failure.file_name for failure in failures.list_failures()]


def test_keeps_who_sent_what_and_why(failures: ImportFailures, user_id: int) -> None:
    failures.record(user_id, "beach.jpg", UNSUPPORTED)
    failures.record(user_id, "waves.mp4", file_too_large(1000, "videos"))

    newest, oldest = failures.list_failures()

    assert (newest.user_id, newest.file_name, newest.code, newest.title, newest.detail) == (
        user_id, "waves.mp4", "file_too_large", "File too large", "The server accepts videos of at most 1000 bytes."
    )
    assert (oldest.file_name, oldest.code, oldest.title) == ("beach.jpg", "unsupported_media_type", UNSUPPORTED.title)
    assert utc_now() - timedelta(minutes=1) < oldest.created_at <= newest.created_at <= utc_now()


@pytest.mark.parametrize(
    "problem",
    [
        Problem(409, "duplicate_media", "Already in the library"),
        Problem(403, "tag_restricted", "Tag not allowed"),
        Problem(422, "invalid_tag", "Invalid tag"),
        Problem(422, "checksum_mismatch", "File damaged on the way"),
        Problem(422, "validation_error", "Invalid request"),
    ],
    ids=lambda problem: problem.code,
)
def test_keeps_only_problems_of_the_file_itself(failures: ImportFailures, user_id: int, problem: Problem) -> None:
    failures.record(user_id, "beach.jpg", problem)

    assert failures.list_failures() == []


def test_cuts_a_long_file_name(failures: ImportFailures, user_id: int) -> None:
    failures.record(user_id, "a" * 300 + ".jpg", UNSUPPORTED)

    assert file_names(failures) == ["a" * 255]


def test_keeps_only_the_newest(failures: ImportFailures, user_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("photobook_db.services.importer._failures.FAILURES_KEPT", 3)

    for number in range(5):
        failures.record(user_id, f"{number}.jpg", UNSUPPORTED)

    assert file_names(failures) == ["4.jpg", "3.jpg", "2.jpg"]


def test_dismisses_one_or_all(failures: ImportFailures, user_id: int) -> None:
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        failures.record(user_id, name, UNSUPPORTED)
    first = failures.list_failures()[-1]

    failures.dismiss(first.id)
    failures.dismiss(first.id)  # by a second admin at the same time: no error

    assert file_names(failures) == ["c.jpg", "b.jpg"]
    assert failures.dismiss_all() == 2
    assert failures.list_failures() == []


def test_forgets_failures_after_30_days(failures: ImportFailures, user_id: int, database: Database) -> None:
    failures.record(user_id, "old.jpg", UNSUPPORTED)
    failures.record(user_id, "new.jpg", UNSUPPORTED)
    thirty_days_ago = utc_now() - timedelta(days=30)
    with database.session() as session:
        for name, created_at in (("old.jpg", thirty_days_ago), ("new.jpg", thirty_days_ago + timedelta(hours=1))):
            session.execute(update(ImportFailure).where(ImportFailure.file_name == name).values(created_at=created_at))
        session.commit()

    assert failures.remove_expired() == 1
    assert file_names(failures) == ["new.jpg"]


def test_a_removed_users_failures_stay(failures: ImportFailures, user_id: int, database: Database) -> None:
    failures.record(user_id, "beach.jpg", UNSUPPORTED)

    AuthService(database).delete_user(user_id)

    assert [failure.user_id for failure in failures.list_failures()] == [None]
