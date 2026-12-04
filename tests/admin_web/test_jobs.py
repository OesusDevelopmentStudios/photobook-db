# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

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


def test_lists_the_jobs(admin_browser: TestClient) -> None:
    job = finished_job(admin_browser)

    page = admin_browser.get(f"/admin/import/{job.id}").text

    assert '<span class="status status-done">Done</span>' in page
    assert REFRESH not in page  # finished: nothing more to show
    assert f'<a href="/admin/import/{job.id}">{job.id}</a>' in admin_browser.get("/admin/import").text
    assert f'<a href="/admin/import/{job.id}">{job.id}</a>' in admin_browser.get("/admin").text


def test_offers_no_folder_import(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/import").text

    assert "Import Folder" not in page and "/admin/import/new" not in page


def test_unfinished_job_page_reloads_itself(admin_browser: TestClient) -> None:
    job_id = queued_job(admin_browser).id

    page = admin_browser.get(f"/admin/import/{job_id}").text

    assert REFRESH in page
    assert '<span class="status status-queued">Waiting</span>' in page
    assert REFRESH in admin_browser.get("/admin/import").text


def test_failed_job_shows_why(admin_browser: TestClient) -> None:
    job_id = queued_job(admin_browser).id
    with admin_browser.app.state.database.session() as session:
        session.execute(update(Job).values(status=JobStatus.FAILED, error="The disk is full."))
        session.commit()

    page = admin_browser.get(f"/admin/import/{job_id}").text

    assert "The job failed: The disk is full." in page
    assert '<span class="status status-failed">Failed</span>' in page


def test_relayout_job_is_linked_from_the_settings(admin_browser: TestClient) -> None:
    _settings, job = admin_browser.app.state.server_settings.change(
        SettingsChanges(path_template="{category}/{year}"), None
    )
    assert job is not None

    wait_for_job(admin_browser.app.state.jobs, job.id)
    page = admin_browser.get(f"/admin/import/{job.id}").text

    assert "Moving files to the path template" in page
    assert "<dt>Moved</dt><dd>0</dd>" in page


def start_removal(browser: TestClient) -> Response:
    form = {"csrf_token": csrf_token_in(browser.get("/admin/import").text)}
    return browser.post("/admin/import/remove-finished", data=form, follow_redirects=False)


def test_removes_the_finished_jobs(admin_browser: TestClient) -> None:
    finished_job(admin_browser)
    assert "24 hours after they finish." in admin_browser.get("/admin/import").text

    response = start_removal(admin_browser)

    assert (response.status_code, response.headers["location"]) == (303, "/admin/import?removed=1")
    page = admin_browser.get(response.headers["location"]).text
    assert "1 finished job removed." in page
    assert '<span class="disabled-reason" title="There are no finished jobs.">' in page


def test_page_is_called_import(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/import").text

    assert "<title>Import – photobook-db</title>" in page
    assert "<h1>Import</h1>" in page


@pytest.mark.parametrize(
    "old_url, new_url",
    [
        ("/admin/jobs", "/admin/import"),
        ("/admin/jobs/", "/admin/import"),
        ("/admin/jobs/import", "/admin/import"),  # the folder import form, gone
        ("/admin/import/new", "/admin/import"),
        ("/admin/jobs/7", "/admin/import/7"),
        ("/admin/jobs//elsewhere.example", "/admin/import//elsewhere.example"),  # never leaves /admin/import
    ],
)
def test_old_addresses_lead_to_the_import_pages(client: TestClient, old_url: str, new_url: str) -> None:
    response = client.get(old_url, follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (301, new_url)


def test_shows_a_meta_tags_job(admin_browser: TestClient) -> None:
    job = finished_job(admin_browser)

    page = admin_browser.get(f"/admin/import/{job.id}").text

    assert "Meta tags for the photos and videos stored before" in page
    assert "<dt>Tagged</dt><dd>0</dd>" in page


def test_shows_which_files_failed(admin_browser: TestClient) -> None:
    job = finished_job(admin_browser)
    with admin_browser.app.state.database.session() as session:
        failed = {"tagged": 0, "failed": [{"media_id": 7, "code": "unreadable"}]}
        session.execute(update(Job).where(Job.id == job.id).values(result=failed))
        session.commit()

    page = admin_browser.get(f"/admin/import/{job.id}").text

    assert "<tr><td>7</td><td><code>unreadable</code></td></tr>" in page


def test_unknown_job_is_a_404_page(admin_browser: TestClient) -> None:
    response = admin_browser.get("/admin/import/999")

    assert response.status_code == 404
    assert "This job does not exist." in response.text
