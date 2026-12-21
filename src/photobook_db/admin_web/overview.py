# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from fastapi import Request
from fastapi.responses import HTMLResponse

import photobook_db
from photobook_db.admin_web._session import AdminPage
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web.jobs import REFRESH_SECONDS, UNFINISHED, usernames
from photobook_db.services.importer import FAILURE_LIFETIME
from photobook_db.services.jobs import SUCCESSFUL_JOB_LIFETIME


def overview(request: Request, session: AdminPage, removed: int | None = None) -> HTMLResponse:
    """Reloads itself while a job is unfinished or an upload arrives, as a job's page does."""
    state = request.app.state
    jobs = state.jobs.list_jobs()
    running = [job for job in jobs if job.status in UNFINISHED]
    uploads = state.uploads_in_progress.current()
    context = {
        "session": session,
        "version": photobook_db.__version__,
        "started_at": state.started_at,
        "update_check": state.updates.enabled(),
        "last_update_check": state.updates.last_check(),
        "library_size": state.media.library_size(),
        "user_count": len(state.auth.list_users()),
        "settings": state.server_settings.current(),
        "folders": state.server_management.host_folders(),
        "disks": state.server_management.disk_space(),
        "running_jobs": running,
        "uploads": uploads,
        "finished_jobs": [job for job in jobs if job.status not in UNFINISHED],
        "import_failures": state.import_failures.list_failures(),
        "failure_lifetime_days": FAILURE_LIFETIME.days,
        "usernames": usernames(request),
        "refresh_seconds": REFRESH_SECONDS if running or uploads else None,
        "lifetime_hours": int(SUCCESSFUL_JOB_LIFETIME.total_seconds() // 3600),
        "removed": removed,
    }
    return templates.TemplateResponse(request, "overview.html", context)
