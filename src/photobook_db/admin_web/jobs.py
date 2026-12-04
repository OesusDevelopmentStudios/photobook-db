# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Pages of unfinished jobs reload themselves, so progress shows without JavaScript."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from photobook_db.admin_web._session import AdminForm, AdminPage, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.services.jobs import SUCCESSFUL_JOB_LIFETIME, JobInfo, JobStatus
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/import")
old_urls = APIRouter(prefix="/jobs")  # bookmarks may still lead here

REFRESH_SECONDS = 2  # the worker writes progress about once a second
UNFINISHED = (JobStatus.QUEUED, JobStatus.RUNNING)


@router.get("", response_class=HTMLResponse)
def jobs_page(request: Request, session: AdminPage, removed: int | None = None) -> HTMLResponse:
    jobs = request.app.state.jobs.list_jobs()
    context = {
        "session": session,
        "jobs": jobs,
        "usernames": _usernames(request),
        "refresh_seconds": REFRESH_SECONDS if any(job.status in UNFINISHED for job in jobs) else None,
        "has_finished_jobs": any(job.status not in UNFINISHED for job in jobs),
        "lifetime_hours": int(SUCCESSFUL_JOB_LIFETIME.total_seconds() // 3600),
        "removed": removed,
    }
    return templates.TemplateResponse(request, "jobs.html", context)


@router.post("/remove-finished")
def remove_finished_jobs(request: Request, _session: AdminForm) -> RedirectResponse:
    removed = request.app.state.jobs.remove_finished_jobs()
    return RedirectResponse(f"/admin/import?removed={removed}", status_code=303)


@router.get("/new")
def folder_import_page_gone() -> RedirectResponse:
    """Bookmarks of the folder import form lead to the jobs."""
    return RedirectResponse("/admin/import", status_code=301)


@router.get("/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, session: AdminPage, job_id: int) -> HTMLResponse:
    try:
        job: JobInfo = request.app.state.jobs.get_job(job_id)
    except Problem:
        raise PageError(404, "This job does not exist.") from None

    context = {
        "session": session,
        "job": job,
        "usernames": _usernames(request),
        "refresh_seconds": REFRESH_SECONDS if job.status in UNFINISHED else None,
    }
    return templates.TemplateResponse(request, "job.html", context)


@old_urls.get("")
@old_urls.get("/{rest:path}")
def moved_to_import(rest: str = "") -> RedirectResponse:
    """The target always stays under /admin/import, whatever `rest` holds."""
    target = "/admin/import" if rest == "import" else f"/admin/import/{rest}".removesuffix("/")
    return RedirectResponse(target, status_code=301)


def _usernames(request: Request) -> dict[int, str]:
    return {user.id: user.username for user in request.app.state.auth.list_users()}
