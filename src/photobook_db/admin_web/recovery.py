# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What users deleted in the app, until it is deleted for good: whole deletions or single files can be brought back."""

from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._session import AdminForm, AdminPage, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.services.media import DeletionInfo, MediaService
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

router = APIRouter(prefix="/recovery")

THUMBNAIL_SIZE = 256


@router.get("", response_class=HTMLResponse)
def recovery_page(request: Request, session: AdminPage, undone: int | None = None) -> HTMLResponse:
    now = utc_now()
    rows = [
        (deletion, time_left(deletion, now), deletion.is_expired(now)) for deletion in _media(request).list_deletions()
    ]
    context = {"session": session, "rows": rows, "undone": undone}
    return templates.TemplateResponse(request, "recovery.html", context)


@router.get("/{deletion_id}/undo", response_class=HTMLResponse)
def confirm_undo(request: Request, session: AdminPage, deletion_id: int) -> HTMLResponse:
    context = {"session": session, "deletion": _existing_deletion(request, deletion_id)}
    return templates.TemplateResponse(request, "recovery_undo.html", context)


@router.post("/{deletion_id}/undo")
def undo(request: Request, _session: AdminForm, deletion_id: int) -> RedirectResponse:
    try:
        restored = _media(request).undo_deletion(deletion_id)
    except Problem as problem:
        raise PageError(problem.status, "This deletion was undone already, or is deleted for good.") from None

    return RedirectResponse(f"/admin/recovery?undone={restored}", status_code=303)


@router.post("/media/{media_id}/undo")
def undo_one(request: Request, _session: AdminForm, media_id: int) -> RedirectResponse:
    try:
        _media(request).undo_media_deletion(media_id)
    except Problem as problem:
        raise PageError(problem.status, "This photo or video is back already, or is deleted for good.") from None

    return RedirectResponse("/admin/recovery?undone=1", status_code=303)


@router.get("/media/{media_id}/thumbnail")
def deleted_media_thumbnail(request: Request, _session: AdminPage, media_id: int) -> Response:
    """Only for the admin's session: the API answers 404 for deleted media, to everyone."""
    state = request.app.state
    try:
        record = _media(request).get_deleted_media(media_id)
    except Problem as problem:
        raise PageError(problem.status, "This photo or video is not deleted.") from None

    thumbnail = state.previews.thumbnail_path(record.sha256, THUMBNAIL_SIZE, record.revision)
    if not thumbnail.exists():
        state.previews.create_thumbnails(
            state.storage.absolute_path(record.storage_path),
            record.sha256,
            record.revision,
            record.duration_ms if record.media_kind == "video" else None,
        )

    return FileResponse(thumbnail, media_type="image/webp", headers={"Cache-Control": "private, max-age=3600"})


def time_left(deletion: DeletionInfo, now: datetime) -> str:
    """Whole days, on the last day whole hours (rounded down, so it never promises more than there is)."""
    left = deletion.expires_at - now
    if left <= timedelta(0):
        return "being deleted for good"

    if left >= timedelta(days=1):
        days = left // timedelta(days=1)
        return "1 day left" if days == 1 else f"{days} days left"

    hours = max(0, left // timedelta(hours=1))
    if hours == 0:
        return "less than an hour left"

    return "1 hour left" if hours == 1 else f"{hours} hours left"


def _existing_deletion(request: Request, deletion_id: int) -> DeletionInfo:
    deletion = next((found for found in _media(request).list_deletions() if found.id == deletion_id), None)
    if deletion is None:
        raise PageError(404, "This deletion was undone already, or is deleted for good.")

    return deletion


def _media(request: Request) -> MediaService:
    return request.app.state.media
