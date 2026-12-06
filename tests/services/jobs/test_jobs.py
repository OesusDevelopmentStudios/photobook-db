# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The job worker with test jobs, on a real database and a real worker thread."""

import logging
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import event, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from photobook_db.db import Database
from photobook_db.db.models import Job
from photobook_db.services.auth import AuthService, Role, UserInfo
from photobook_db.services.jobs import JobContext, JobKind, JobsService, JobStatus
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

from ...helpers import PASSWORD, wait_for_job

TEST_KIND = JobKind.RELAYOUT  # any kind will do; the tests register their own handlers


@pytest.fixture
def admin(database: Database) -> UserInfo:
    return AuthService(database).create_user("admin_user", PASSWORD, Role.ADMIN)


@pytest.fixture
def jobs(database: Database) -> Iterator[JobsService]:
    service = JobsService(database)
    yield service
    service.stop()


def count_items(context: JobContext) -> dict[str, Any]:
    total = context.params["items"]
    for item in range(total):
        context.report_progress(item + 1, total)

    return {"counted": total}


def test_runs_a_job_and_keeps_its_result(jobs: JobsService, admin: UserInfo) -> None:
    jobs.register(TEST_KIND, count_items)
    jobs.start()

    submitted = jobs.submit(TEST_KIND, {"items": 3}, admin.id)
    finished = wait_for_job(jobs, submitted.id)

    assert submitted.status == JobStatus.QUEUED
    assert (finished.status, finished.result, finished.error) == (JobStatus.DONE, {"counted": 3}, None)
    assert (finished.progress_done, finished.progress_total) == (3, 3)
    assert finished.finished_at is not None


# The worker may claim a job the moment it is committed; submit() must still say how it submitted it.
def test_submit_says_queued_even_if_the_worker_is_quicker(
    jobs: JobsService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened_session = database.session

    def session_after_which_the_worker_claims() -> Session:
        session = opened_session()

        @event.listens_for(session, "after_commit")
        def claim(_session: Session) -> None:
            with database.engine.begin() as connection:
                connection.execute(update(Job).values(status=JobStatus.RUNNING))

        return session

    monkeypatch.setattr(database, "session", session_after_which_the_worker_claims)

    assert jobs.submit(TEST_KIND, {}, None).status == JobStatus.QUEUED


def test_expected_error_is_kept_as_text(jobs: JobsService) -> None:
    def refuse(context: JobContext) -> dict[str, Any]:
        raise Problem(422, "validation_error", "Invalid path template", "The template has no {year}.")

    jobs.register(TEST_KIND, refuse)
    jobs.start()

    finished = wait_for_job(jobs, jobs.submit(TEST_KIND, {}, None).id)

    assert (finished.status, finished.error) == (JobStatus.FAILED, "Invalid path template. The template has no {year}.")


def test_unexpected_error_gives_a_trace_id_in_the_log(
    jobs: JobsService, caplog: pytest.LogCaptureFixture
) -> None:
    def crash(context: JobContext) -> dict[str, Any]:
        raise RuntimeError("bug")

    jobs.register(TEST_KIND, crash)
    jobs.start()

    with caplog.at_level(logging.ERROR):
        finished = wait_for_job(jobs, jobs.submit(TEST_KIND, {}, None).id)

    trace_id = finished.error.split("trace id ")[1].split(" ")[0]
    assert finished.status == JobStatus.FAILED
    assert trace_id in caplog.text


def test_worker_survives_a_database_error(jobs: JobsService, monkeypatch: pytest.MonkeyPatch) -> None:
    remove_expired_jobs = jobs.remove_expired_jobs
    calls = 0

    def locked_the_first_time() -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("DELETE FROM job", {}, Exception("database is locked"))

        return remove_expired_jobs()

    monkeypatch.setattr(jobs, "remove_expired_jobs", locked_the_first_time)
    jobs.register(TEST_KIND, count_items)
    submitted = jobs.submit(TEST_KIND, {"items": 1}, None)
    jobs.start()

    assert wait_for_job(jobs, submitted.id).status == JobStatus.DONE


def test_job_without_handler_fails(jobs: JobsService) -> None:
    jobs.start()

    finished = wait_for_job(jobs, jobs.submit(JobKind.RELAYOUT, {}, None).id)

    assert finished.status == JobStatus.FAILED
    assert "No handler" in finished.error


def test_runs_one_job_at_a_time_oldest_first(jobs: JobsService) -> None:
    order: list[int] = []
    running = threading.Lock()

    def record(context: JobContext) -> dict[str, Any]:
        assert running.acquire(blocking=False), "two jobs ran at the same time"
        order.append(context.params["number"])
        time.sleep(0.02)
        running.release()
        return {}

    jobs.register(TEST_KIND, record)
    submitted = [jobs.submit(TEST_KIND, {"number": number}, None) for number in range(4)]
    jobs.start()

    for job in submitted:
        assert wait_for_job(jobs, job.id).status == JobStatus.DONE

    assert order == [0, 1, 2, 3]


def test_stopping_queues_the_running_job_again(database: Database) -> None:
    started = threading.Event()

    def endless(context: JobContext) -> dict[str, Any]:
        started.set()
        while True:
            context.report_progress(0, None)  # raises StopRequested once the server stops
            time.sleep(0.01)

    first_run = JobsService(database)
    first_run.register(TEST_KIND, endless)
    first_run.start()
    job = first_run.submit(TEST_KIND, {"items": 2}, None)
    assert started.wait(5)

    first_run.stop()

    assert first_run.get_job(job.id).status == JobStatus.QUEUED
    second_run = JobsService(database)
    second_run.register(TEST_KIND, count_items)
    second_run.start()
    assert wait_for_job(second_run, job.id).status == JobStatus.DONE
    second_run.stop()


def test_job_left_running_by_a_crash_runs_again(
    jobs: JobsService, database: Database
) -> None:
    job = jobs.submit(TEST_KIND, {"items": 1}, None)
    with database.session() as session:  # as if the server had crashed while running it
        session.execute(update(Job).where(Job.id == job.id).values(status=JobStatus.RUNNING))
        session.commit()

    jobs.register(TEST_KIND, count_items)
    jobs.start()

    assert wait_for_job(jobs, job.id).status == JobStatus.DONE


def job_in_state(database: Database, jobs: JobsService, status: JobStatus, finished_hours_ago: float | None) -> int:
    job_id = jobs.submit(TEST_KIND, {}, None).id  # the worker is not started: the state stays as set here
    finished_at = None if finished_hours_ago is None else utc_now() - timedelta(hours=finished_hours_ago)
    with database.session() as session:
        session.execute(update(Job).where(Job.id == job_id).values(status=status, finished_at=finished_at))
        session.commit()

    return job_id


def test_removes_successful_jobs_a_day_after_they_finished(
    database: Database, jobs: JobsService
) -> None:
    old_success = job_in_state(database, jobs, JobStatus.DONE, finished_hours_ago=25)
    recent_success = job_in_state(database, jobs, JobStatus.DONE, finished_hours_ago=23)
    old_failure = job_in_state(database, jobs, JobStatus.FAILED, finished_hours_ago=25)
    waiting = job_in_state(database, jobs, JobStatus.QUEUED, finished_hours_ago=None)

    assert jobs.remove_expired_jobs() == 1
    remaining = {job.id for job in jobs.list_jobs()}
    assert old_success not in remaining
    assert remaining == {recent_success, old_failure, waiting}


def test_worker_removes_expired_jobs_when_it_starts(
    database: Database, jobs: JobsService
) -> None:
    job_in_state(database, jobs, JobStatus.DONE, finished_hours_ago=25)

    jobs.start()

    deadline = time.monotonic() + 5
    while jobs.list_jobs() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert jobs.list_jobs() == []


def test_removes_every_finished_job_on_request(
    database: Database, jobs: JobsService
) -> None:
    job_in_state(database, jobs, JobStatus.DONE, finished_hours_ago=1)
    job_in_state(database, jobs, JobStatus.FAILED, finished_hours_ago=1)
    running = job_in_state(database, jobs, JobStatus.RUNNING, finished_hours_ago=None)
    waiting = job_in_state(database, jobs, JobStatus.QUEUED, finished_hours_ago=None)

    assert jobs.remove_finished_jobs() == 2
    assert {job.id for job in jobs.list_jobs()} == {running, waiting}
