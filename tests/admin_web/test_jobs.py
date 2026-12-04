# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The jobs on the overview, and each job's page."""

import re

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update

from photobook_db.db.models import Job
from photobook_db.services.jobs import JobInfo, JobKind, JobStatus
from photobook_db.services.server_settings import SettingsChanges

from ..helpers import wait_for_job
from .conftest import csrf_token_in

REFRESH = '<meta http-equiv="refresh" content="2">'


def finished_job(browser: TestClient) -> JobInfo:
    jobs = browser.app.state.jobs
    return wait_for_job(jobs, jobs.submit(JobKind.META_TAGS, {}, None).id)


def queued_job(browser: TestClient) -> JobInfo:
    browser.app.state.jobs.stop()  # the job stays queued
    return browser.app.state.jobs.submit(JobKind.META_TAGS, {}, None)


def section(page: str, heading: str) -> str:
    """From the heading to the next one."""
    return re.split(r"<h2>", page.split(f"<h2>{heading}</h2>")[1])[0]


def test_overview_lists_running_and_finished_jobs_apart(admin_browser: TestClient) -> None:
    finished = finished_job(admin_browser)
    running = queued_job(admin_browser)

    page = admin_browser.get("/admin").text

    link = '<a href="/admin/jobs/{}">{}</a>'
    assert link.format(running.id, running.id) in section(page, "Running jobs")
    assert link.format(finished.id, finished.id) not in section(page, "Running jobs")
    assert link.format(finished.id, finished.id) in section(page, "Finished jobs")
    assert link.format(running.id, running.id) not in section(page, "Finished jobs")


def test_overview_without_jobs(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin").text

    assert "No running jobs." in page and "No finished jobs." in page
    assert REFRESH not in page


def test_job_page_leads_back_to_the_overview(admin_browser: TestClient) -> None:
    job = finished_job(admin_browser)

    page = admin_browser.get(f"/admin/jobs/{job.id}").text

    assert '<span class="status status-done">Done</span>' in page
    assert REFRESH not in page  # finished: nothing more to show
    assert '<a class="button back" href="/admin" aria-label="Back to Overview">' in page
    assert '<a href="/admin" aria-current="page">Overview</a>' in page  # its tab


def test_unfinished_job_page_reloads_itself(admin_browser: TestClient) -> None:
    job_id = queued_job(admin_browser).id

    page = admin_browser.get(f"/admin/jobs/{job_id}").text

    assert REFRESH in page
    assert '<span class="status status-queued">Waiting</span>' in page
    assert REFRESH in admin_browser.get("/admin").text


def test_failed_job_shows_why(admin_browser: TestClient) -> None:
    job_id = queued_job(admin_browser).id
    with admin_browser.app.state.database.session() as session:
        session.execute(update(Job).values(status=JobStatus.FAILED, error="The disk is full."))
        session.commit()

    page = admin_browser.get(f"/admin/jobs/{job_id}").text

    assert "The job failed: The disk is full." in page
    assert '<span class="status status-failed">Failed</span>' in page


def test_relayout_job_is_linked_from_the_settings(admin_browser: TestClient) -> None:
    _settings, job = admin_browser.app.state.server_settings.change(
        SettingsChanges(path_template="{category}/{year}"), None
    )
    assert job is not None

    wait_for_job(admin_browser.app.state.jobs, job.id)
    page = admin_browser.get(f"/admin/jobs/{job.id}").text

    assert "Moving files to the path template" in page
    assert "<dt>Moved</dt><dd>0</dd>" in page


def start_removal(browser: TestClient) -> Response:
    form = {"csrf_token": csrf_token_in(browser.get("/admin").text)}
    return browser.post("/admin/jobs/remove-finished", data=form, follow_redirects=False)


def test_removes_the_finished_jobs(admin_browser: TestClient) -> None:
    finished_job(admin_browser)
    assert "24 hours after they finish." in admin_browser.get("/admin").text

    response = start_removal(admin_browser)

    assert (response.status_code, response.headers["location"]) == (303, "/admin?removed=1")
    page = admin_browser.get(response.headers["location"]).text
    assert "1 finished job removed." in page
    assert '<span class="disabled-reason" title="There are no finished jobs.">' in page


@pytest.mark.parametrize(
    "old_url, new_url",
    [
        ("/admin/import", "/admin"),
        ("/admin/import/", "/admin"),
        ("/admin/import/new", "/admin"),  # the folder import form, gone
        ("/admin/jobs", "/admin"),
        ("/admin/jobs/import", "/admin"),  # its address before that
        ("/admin/import/7", "/admin/jobs/7"),
        ("/admin/import//elsewhere.example", "/admin/jobs//elsewhere.example"),  # never leaves /admin
    ],
)
def test_old_addresses_lead_to_the_overview_and_the_job_pages(client: TestClient, old_url: str, new_url: str) -> None:
    response = client.get(old_url, follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (301, new_url)


def test_shows_a_meta_tags_job(admin_browser: TestClient) -> None:
    job = finished_job(admin_browser)

    page = admin_browser.get(f"/admin/jobs/{job.id}").text

    assert "Meta tags for the photos and videos stored before" in page
    assert "<dt>Tagged</dt><dd>0</dd>" in page


def test_shows_which_files_failed(admin_browser: TestClient) -> None:
    job = finished_job(admin_browser)
    with admin_browser.app.state.database.session() as session:
        failed = {"tagged": 0, "failed": [{"media_id": 7, "code": "unreadable"}]}
        session.execute(update(Job).where(Job.id == job.id).values(result=failed))
        session.commit()

    page = admin_browser.get(f"/admin/jobs/{job.id}").text

    assert "<tr><td>7</td><td><code>unreadable</code></td></tr>" in page


def test_unknown_job_is_a_404_page(admin_browser: TestClient) -> None:
    response = admin_browser.get("/admin/jobs/999")

    assert response.status_code == 404
    assert "This job does not exist." in response.text
