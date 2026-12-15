# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The warnings on the overview: uploads refused for the file itself."""

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from photobook_db.admin_web._session import AdminForm
from photobook_db.services.importer import ImportFailures
from photobook_db.utils.integers import Int64

router = APIRouter(prefix="/warnings")


@router.post("/{failure_id}/dismiss")
def dismiss(request: Request, _session: AdminForm, failure_id: Int64) -> RedirectResponse:
    _import_failures(request).dismiss(failure_id)
    return RedirectResponse("/admin", status_code=303)


@router.post("/dismiss-all")
def dismiss_all(request: Request, _session: AdminForm) -> RedirectResponse:
    _import_failures(request).dismiss_all()
    return RedirectResponse("/admin", status_code=303)


def _import_failures(request: Request) -> ImportFailures:
    return request.app.state.import_failures
