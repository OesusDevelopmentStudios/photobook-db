# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, delete, select, update

from photobook_db.db import Database
from photobook_db.db.models import Job
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

PROGRESS_INTERVAL_SECONDS = 1.0
IDLE_WAIT_SECONDS = 5.0
LIST_LIMIT = 100
SUCCESSFUL_JOB_LIFETIME = timedelta(hours=24)  # failed jobs are kept
CLEANUP_INTERVAL_SECONDS = 600.0

_logger = logging.getLogger(__name__)


class JobKind(StrEnum):
    RELAYOUT = "relayout"
    META_TAGS = "meta_tags"
    PURGE_DELETIONS = "purge_deletions"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


FINISHED_STATUSES = (JobStatus.DONE, JobStatus.FAILED)


@dataclass(frozen=True)
class JobInfo:
    id: int
    kind: str
    status: JobStatus
    params: dict[str, Any]
    progress_done: int
    progress_total: int | None
    result: dict[str, Any] | None
    error: str | None
    created_by: int | None
    created_at: datetime
    finished_at: datetime | None


class StopRequested(Exception):
    """Raised by JobContext when the server is stopping; the job is run again after the next start."""


class JobContext:
    """Jobs call report_progress between items, so they stop between items, never inside one."""

    def __init__(self, service: "JobsService", job_id: int, params: dict[str, Any], created_by: int | None) -> None:
        self.params = params
        self.created_by = created_by
        self._service = service
        self._job_id = job_id
        self._last_written = 0.0

    def report_progress(self, done: int, total: int | None) -> None:
        """Raises StopRequested if the server is stopping."""
        if self._service.stopping:
            raise StopRequested

        now = time.monotonic()
        if now - self._last_written >= PROGRESS_INTERVAL_SECONDS or done == total:
            self._service._write_progress(self._job_id, done, total)
            self._last_written = now


JobHandler = Callable[[JobContext], dict[str, Any]]


class JobsService:
    """No external queue: one more service to run would be too much on a Raspberry Pi."""

    def __init__(self, database: Database) -> None:
        self._database = database
        self._handlers: dict[str, JobHandler] = {}
        self._housekeeping: list[Callable[[], object]] = []
        self._wake_up = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def register(self, kind: JobKind, handler: JobHandler) -> None:
        self._handlers[kind] = handler

    def add_housekeeping(self, check: Callable[[], object]) -> None:
        """Run by the worker at its start and every CLEANUP_INTERVAL_SECONDS, e.g. to submit a job when one is due."""
        self._housekeeping.append(check)

    def start(self) -> None:
        """Jobs a restart interrupted are queued again: every job can safely run twice."""
        with self._database.session() as session:
            session.execute(update(Job).where(Job.status == JobStatus.RUNNING).values(status=JobStatus.QUEUED))
            session.commit()

        self._stop.clear()
        self._thread = threading.Thread(target=self._work, name="photobook-jobs", daemon=True)
        self._thread.start()

    def stop(self, timeout_seconds: float = 30.0) -> None:
        """Asks the running job to stop after its current item and waits for the worker."""
        self._stop.set()
        self._wake_up.set()
        if self._thread is not None:
            self._thread.join(timeout_seconds)

    def submit(self, kind: JobKind, params: dict[str, Any], user_id: int | None) -> JobInfo:
        job = Job(
            kind=kind,
            status=JobStatus.QUEUED,
            params=params,
            progress_done=0,
            progress_total=None,
            created_by=user_id,
            created_at=utc_now(),
        )
        with self._database.session() as session:
            session.add(job)
            session.flush()  # for its id
            info = _job_info(job)  # before the commit: after it, the worker may have claimed the job already
            session.commit()

        self._wake_up.set()
        return info

    def get_job(self, job_id: int) -> JobInfo:
        """Raises 404 not_found."""
        with self._database.session() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise Problem(404, "not_found", "Job not found")

            return _job_info(job)

    def list_jobs(self) -> list[JobInfo]:
        """Newest first, at most LIST_LIMIT."""
        query = select(Job).order_by(Job.id.desc()).limit(LIST_LIMIT)
        with self._database.session() as session:
            return [_job_info(job) for job in session.scalars(query)]

    def has_unfinished_job(self, kind: JobKind) -> bool:
        query = select(Job.id).where(Job.kind == kind, Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]))
        with self._database.session() as session:
            return session.scalar(query.limit(1)) is not None

    def remove_finished_jobs(self) -> int:
        return self._remove(Job.status.in_(FINISHED_STATUSES))

    def remove_expired_jobs(self) -> int:
        """Failed jobs stay, so that the admin sees why."""
        expired = utc_now() - SUCCESSFUL_JOB_LIFETIME
        return self._remove((Job.status == JobStatus.DONE) & (Job.finished_at < expired))

    def _remove(self, condition: ColumnElement[bool]) -> int:
        with self._database.session() as session:
            result = session.execute(delete(Job).where(condition))
            session.commit()
            return result.rowcount

    def _work(self) -> None:
        last_cleanup: float | None = None
        while not self._stop.is_set():
            try:
                if last_cleanup is None or time.monotonic() - last_cleanup >= CLEANUP_INTERVAL_SECONDS:
                    self.remove_expired_jobs()
                    self._run_housekeeping()
                    last_cleanup = time.monotonic()

                if self._run_next_job():
                    continue
            except Exception:  # e.g. a locked database: the worker must not end, or no job runs until a restart
                _logger.exception("The job worker failed; it tries again")

            self._wake_up.wait(IDLE_WAIT_SECONDS)
            self._wake_up.clear()

    def _run_housekeeping(self) -> None:
        for check in self._housekeeping:
            try:
                check()
            except Exception:
                _logger.exception("A housekeeping check failed; it runs again later")

    def _run_next_job(self) -> bool:
        """False if there was none."""
        job = self._claim_next_job()
        if job is None:
            return False

        handler = self._handlers.get(job.kind)
        try:
            if handler is None:
                raise Problem(500, "unknown_job", "Unknown job", f"No handler for jobs of kind {job.kind!r}.")

            result = handler(JobContext(self, job.id, job.params, job.created_by))
        except StopRequested:
            self._requeue(job.id)
            return True
        except Problem as problem:
            self._finish(job.id, JobStatus.FAILED, error=f"{problem.title}. {problem.detail or ''}".strip())
            return True
        except Exception:
            trace_id = uuid.uuid4().hex
            _logger.exception("Job %s failed, trace id %s", job.id, trace_id)
            self._finish(job.id, JobStatus.FAILED, error=f"Internal error; trace id {trace_id} in the server log")
            return True

        self._finish(job.id, JobStatus.DONE, result=result)
        return True

    def _claim_next_job(self) -> JobInfo | None:
        with self._database.session() as session:
            job = session.scalars(select(Job).where(Job.status == JobStatus.QUEUED).order_by(Job.id).limit(1)).first()
            if job is None:
                return None

            job.status = JobStatus.RUNNING
            session.commit()
            return _job_info(job)

    def _write_progress(self, job_id: int, done: int, total: int | None) -> None:
        with self._database.session() as session:
            session.execute(update(Job).where(Job.id == job_id).values(progress_done=done, progress_total=total))
            session.commit()

    def _requeue(self, job_id: int) -> None:
        with self._database.session() as session:
            session.execute(update(Job).where(Job.id == job_id).values(status=JobStatus.QUEUED))
            session.commit()

    def _finish(
        self, job_id: int, status: JobStatus, result: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        with self._database.session() as session:
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(status=status, result=result, error=error, finished_at=utc_now())
            )
            session.commit()


def _job_info(job: Job) -> JobInfo:
    return JobInfo(
        id=job.id,
        kind=job.kind,
        status=JobStatus(job.status),
        params=dict(job.params),
        progress_done=job.progress_done,
        progress_total=job.progress_total,
        result=job.result,
        error=job.error,
        created_by=job.created_by,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )
