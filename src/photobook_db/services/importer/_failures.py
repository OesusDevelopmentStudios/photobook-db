# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, delete, select

from photobook_db.db import Database
from photobook_db.db.models import ImportFailure
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

FAILURE_LIFETIME = timedelta(days=30)
FAILURES_KEPT = 1000  # so that one user sending broken files again and again cannot fill the database
FILE_NAME_MAX_LENGTH = 255
# Problems of the file itself. A duplicate, a tag the user may not set or a transfer cut short are for the uploader
# to see and to fix, and the app tells them.
RECORDED_CODES = frozenset({"file_too_large", "unsupported_media_type"})


@dataclass(frozen=True)
class ImportFailureInfo:
    id: int
    user_id: int | None  # None: the user was removed
    file_name: str  # "" if the upload never said
    code: str
    title: str
    detail: str | None
    created_at: datetime


class ImportFailures:
    def __init__(self, database: Database) -> None:
        self._database = database

    def record(self, user_id: int, file_name: str, problem: Problem) -> None:
        """Keeps only the problems in RECORDED_CODES; drops the oldest beyond FAILURES_KEPT."""
        if problem.code not in RECORDED_CODES:
            return

        failure = ImportFailure(
            user_id=user_id,
            file_name=file_name[:FILE_NAME_MAX_LENGTH],
            code=problem.code,
            title=problem.title,
            detail=problem.detail,
            created_at=utc_now(),
        )
        with self._database.session() as session:
            session.add(failure)
            session.flush()
            session.execute(delete(ImportFailure).where(ImportFailure.id <= failure.id - FAILURES_KEPT))
            session.commit()

    def list_failures(self) -> list[ImportFailureInfo]:
        """Newest first."""
        with self._database.session() as session:
            failures = session.scalars(select(ImportFailure).order_by(ImportFailure.id.desc()))
            return [_failure_info(failure) for failure in failures]

    def dismiss(self, failure_id: int) -> None:
        """One dismissed already is no error: two admins may dismiss it at once."""
        self._remove(ImportFailure.id == failure_id)

    def dismiss_all(self) -> int:
        return self._remove(ImportFailure.id.is_not(None))

    def remove_expired(self) -> int:
        return self._remove(ImportFailure.created_at <= utc_now() - FAILURE_LIFETIME)

    def _remove(self, condition: ColumnElement[bool]) -> int:
        with self._database.session() as session:
            result = session.execute(delete(ImportFailure).where(condition))
            session.commit()
            return result.rowcount


def _failure_info(failure: ImportFailure) -> ImportFailureInfo:
    return ImportFailureInfo(
        id=failure.id,
        user_id=failure.user_id,
        file_name=failure.file_name,
        code=failure.code,
        title=failure.title,
        detail=failure.detail,
        created_at=failure.created_at,
    )
