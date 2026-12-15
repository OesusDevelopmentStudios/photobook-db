# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The jobs are listed on the overview; each has a page of its own. Pages of unfinished jobs reload themselves, so
progress shows without JavaScript."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from photobook_db.admin_web._session import AdminForm, AdminPage, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.services.jobs import JobInfo, JobStatus
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/jobs")

REFRESH_SECONDS = 2  # the worker writes progress about once a second
UNFINISHED = (JobStatus.QUEUED, JobStatus.RUNNING)


@router.post("/remove-finished")
def remove_finished_jobs(request: Request, _session: AdminForm) -> RedirectResponse:
    removed = request.app.state.jobs.remove_finished_jobs()
    return RedirectResponse(f"/admin?removed={removed}", status_code=303)


@router.get("/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, session: AdminPage, job_id: Int64) -> HTMLResponse:
    try:
        job: JobInfo = request.app.state.jobs.get_job(job_id)
    except Problem:
        raise PageError(404, "This job does not exist.") from None

    context = {
        "session": session,
        "job": job,
        "usernames": usernames(request),
        "refresh_seconds": REFRESH_SECONDS if job.status in UNFINISHED else None,
    }
    return templates.TemplateResponse(request, "job.html", context)


def usernames(request: Request) -> dict[int, str]:
    return {user.id: user.username for user in request.app.state.auth.list_users()}
