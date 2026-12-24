# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What users deleted in the app, until it is deleted for good: whole deletions or single files can be brought back."""

from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._session import AdminForm, AdminPage, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.services.media import DeletionInfo, MediaRecord, MediaService
from photobook_db.services.previews import THUMBNAIL_SIZES
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

router = APIRouter(prefix="/recovery")

NOT_DELETED = "This photo or video is not deleted."
NOT_SHOWN_BY_BROWSERS = {"image/tiff", "image/jp2"}  # Safari aside: a large thumbnail stands in


@router.get("", response_class=HTMLResponse)
def recovery_page(request: Request, session: AdminPage, undone: int | None = None) -> HTMLResponse:
    now = utc_now()
    rows = [
        (deletion, time_left(deletion, now), deletion.is_expired(now)) for deletion in _media(request).list_deletions()
    ]
    context = {"session": session, "rows": rows, "undone": undone}
    return templates.TemplateResponse(request, "recovery.html", context)


@router.get("/{deletion_id}/undo", response_class=HTMLResponse)
def confirm_undo(request: Request, session: AdminPage, deletion_id: Int64) -> HTMLResponse:
    context = {"session": session, "deletion": _existing_deletion(request, deletion_id)}
    return templates.TemplateResponse(request, "recovery_undo.html", context)


@router.post("/{deletion_id}/undo")
def undo(request: Request, _session: AdminForm, deletion_id: Int64) -> RedirectResponse:
    try:
        restored = _media(request).undo_deletion(deletion_id)
    except Problem as problem:
        raise PageError(problem.status, "This deletion was undone already, or is deleted for good.") from None

    return RedirectResponse(f"/admin/recovery?undone={restored}", status_code=303)


@router.post("/media/{media_id}/undo")
def undo_one(request: Request, _session: AdminForm, media_id: Int64) -> RedirectResponse:
    try:
        _media(request).undo_media_deletion(media_id)
    except Problem as problem:
        raise PageError(problem.status, "This photo or video is back already, or is deleted for good.") from None

    return RedirectResponse("/admin/recovery?undone=1", status_code=303)


# Only for the admin's session: the API answers 404 for deleted media, to everyone.
@router.get("/media/{media_id}", response_class=HTMLResponse)
def deleted_media_page(request: Request, session: AdminPage, media_id: Int64) -> HTMLResponse:
    record = _deleted_media(request, media_id)
    deletion = next(
        (found for found in _media(request).list_deletions() if any(item.id == media_id for item in found.items)), None
    )
    if deletion is None:  # brought back this moment
        raise PageError(404, NOT_DELETED)

    index = [item.id for item in deletion.items].index(media_id)
    now = utc_now()
    context = {
        "session": session,
        "media": record,
        "browser_shows_it": record.mime_type not in NOT_SHOWN_BY_BROWSERS,
        "deletion": deletion,
        "position": index + 1,
        "previous": deletion.items[index - 1] if index > 0 else None,
        "next": deletion.items[index + 1] if index + 1 < deletion.media_count else None,
        "left": time_left(deletion, now),
        "expired": deletion.is_expired(now),
    }
    return templates.TemplateResponse(request, "recovery_media.html", context)


@router.get("/media/{media_id}/file")
def deleted_media_file(request: Request, _session: AdminPage, media_id: Int64) -> FileResponse:
    record = _deleted_media(request, media_id)
    return FileResponse(
        request.app.state.storage.absolute_path(record.storage_path),
        media_type=record.mime_type,
        filename=record.original_filename,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store"},  # once deleted for good, no copy stays in the browser
    )


@router.get("/media/{media_id}/thumbnail")
def deleted_media_thumbnail(
    request: Request, _session: AdminPage, media_id: Int64, size: int = THUMBNAIL_SIZES[0]
) -> Response:
    if size not in THUMBNAIL_SIZES:
        raise PageError(404, "There is no thumbnail of this size.")

    state = request.app.state
    record = _deleted_media(request, media_id)
    source = state.storage.absolute_path(record.storage_path)
    thumbnail = state.previews.thumbnail_file(
        source, record.sha256, size, record.revision, record.duration_ms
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

    hours = left // timedelta(hours=1)
    if hours == 0:
        return "less than an hour left"

    return "1 hour left" if hours == 1 else f"{hours} hours left"


def _deleted_media(request: Request, media_id: int) -> MediaRecord:
    try:
        return _media(request).get_deleted_media(media_id)
    except Problem as problem:
        raise PageError(problem.status, NOT_DELETED) from None


def _existing_deletion(request: Request, deletion_id: int) -> DeletionInfo:
    deletion = next((found for found in _media(request).list_deletions() if found.id == deletion_id), None)
    if deletion is None:
        raise PageError(404, "This deletion was undone already, or is deleted for good.")

    return deletion


def _media(request: Request) -> MediaService:
    return request.app.state.media
