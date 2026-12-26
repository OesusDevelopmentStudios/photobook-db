# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What users deleted in the app, until it is deleted for good: whole deletions or single files can be brought back,
or deleted for good without the wait."""

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from photobook_db.admin_web._media_files import browser_shows, file_response, thumbnail_response
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.services.media import DeletedItem, DeletionInfo, DeletionsService, MediaRecord
from photobook_db.services.previews import THUMBNAIL_SIZES
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

router = APIRouter(prefix="/recovery")

NOT_IN_RECOVERY = "This photo or video is not in Recovery."
MEDIA_GONE = "This photo or video is back already, or is deleted for good."
DELETION_GONE = "This deletion was undone already, or is deleted for good."


@router.get("", response_class=HTMLResponse)
def recovery_page(request: Request, session: AdminPage, undone: int | None = None) -> HTMLResponse:
    now = utc_now()
    rows = [(deletion, time_left(deletion, now)) for deletion in _deletions(request).list_deletions()]
    context = {"session": session, "rows": rows, "undone": undone}
    return templates.TemplateResponse(request, "recovery.html", context)


@router.get("/{deletion_id}/undo", response_class=HTMLResponse)
def confirm_undo(request: Request, session: AdminPage, deletion_id: Int64) -> HTMLResponse:
    context = {"session": session, "deletion": _existing_deletion(request, deletion_id)}
    return templates.TemplateResponse(request, "recovery_undo.html", context)


@router.post("/{deletion_id}/undo")
def undo(request: Request, _session: AdminForm, deletion_id: Int64) -> RedirectResponse:
    try:
        restored = _deletions(request).undo_deletion(deletion_id)
    except Problem as problem:
        raise PageError(problem.status, DELETION_GONE) from None

    return RedirectResponse(f"/admin/recovery?undone={restored}", status_code=303)


@router.get("/{deletion_id}/delete", response_class=HTMLResponse)
def confirm_delete(request: Request, session: AdminPage, deletion_id: Int64) -> HTMLResponse:
    deletion = _existing_deletion(request, deletion_id)
    return _delete_question(request, session, deletion, deletion.items, "/admin/recovery")


# created_at: of the deletion the question was about, which may be gone and its id another's by now.
@router.post("/{deletion_id}/delete")
def delete_permanently(
    request: Request, _session: AdminForm, deletion_id: Int64, created_at: Annotated[datetime, Form()]
) -> RedirectResponse:
    try:
        _deletions(request).end_deletion(deletion_id, created_at)
    except Problem as problem:
        raise PageError(problem.status, DELETION_GONE) from None

    request.app.state.purge.start_if_needed()
    return RedirectResponse("/admin/recovery", status_code=303)


@router.get("/media/{media_id}/delete", response_class=HTMLResponse)
def confirm_delete_one(request: Request, session: AdminPage, media_id: Int64) -> HTMLResponse:
    deletion = _deletion_of(request, media_id)
    items = [item for item in deletion.items if item.id == media_id]
    return _delete_question(request, session, deletion, items, f"/admin/recovery/media/{media_id}")


@router.post("/media/{media_id}/delete")
def delete_one_permanently(
    request: Request, _session: AdminForm, media_id: Int64, created_at: Annotated[datetime, Form()]
) -> RedirectResponse:
    try:
        _deletions(request).end_media_deletion(media_id, created_at)
    except Problem as problem:
        raise PageError(problem.status, MEDIA_GONE) from None

    request.app.state.purge.start_if_needed()
    return RedirectResponse("/admin/recovery", status_code=303)


@router.post("/media/{media_id}/undo")
def undo_one(request: Request, _session: AdminForm, media_id: Int64) -> RedirectResponse:
    try:
        _deletions(request).undo_media_deletion(media_id)
    except Problem as problem:
        raise PageError(problem.status, MEDIA_GONE) from None

    return RedirectResponse("/admin/recovery?undone=1", status_code=303)


# Only for the admin's session: the API answers 404 for deleted media, to everyone.
@router.get("/media/{media_id}", response_class=HTMLResponse)
def deleted_media_page(request: Request, session: AdminPage, media_id: Int64) -> HTMLResponse:
    record = _deleted_media(request, media_id)
    deletion = _deletion_of(request, media_id)
    index = [item.id for item in deletion.items].index(media_id)
    context = {
        "session": session,
        "media": record,
        "browser_shows_it": browser_shows(record),
        "deletion": deletion,
        "position": index + 1,
        "previous": deletion.items[index - 1] if index > 0 else None,
        "next": deletion.items[index + 1] if index + 1 < deletion.media_count else None,
        "left": time_left(deletion, utc_now()),
    }
    return templates.TemplateResponse(request, "recovery_media.html", context)


@router.get("/media/{media_id}/file")
def deleted_media_file(request: Request, _session: AdminPage, media_id: Int64) -> FileResponse:
    return file_response(request, _deleted_media(request, media_id))


@router.get("/media/{media_id}/thumbnail")
def deleted_media_thumbnail(
    request: Request, _session: AdminPage, media_id: Int64, size: int = THUMBNAIL_SIZES[0]
) -> FileResponse:
    return thumbnail_response(request, _deleted_media(request, media_id), size)


def time_left(deletion: DeletionInfo, now: datetime) -> str:
    """Whole days, on the last day whole hours (rounded down, so it never promises more than there is)."""
    left = deletion.expires_at - now
    if left >= timedelta(days=1):
        days = left // timedelta(days=1)
        return "1 day left" if days == 1 else f"{days} days left"

    hours = left // timedelta(hours=1)
    if hours < 1:  # below 0 if it ended a moment ago
        return "less than an hour left"

    return "1 hour left" if hours == 1 else f"{hours} hours left"


def _deleted_media(request: Request, media_id: int) -> MediaRecord:
    try:
        return _deletions(request).get_deleted_media(media_id)
    except Problem as problem:
        raise PageError(problem.status, NOT_IN_RECOVERY) from None


def _deletion_of(request: Request, media_id: int) -> DeletionInfo:
    listed = _deletions(request).list_deletions()
    deletion = next((found for found in listed if any(item.id == media_id for item in found.items)), None)
    if deletion is None:
        raise PageError(404, NOT_IN_RECOVERY)

    return deletion


def _delete_question(
    request: Request, session: AdminSession, deletion: DeletionInfo, items: list[DeletedItem], back_path: str
) -> HTMLResponse:
    """Asks before `items`, all of the deletion or one of them, are deleted for good."""
    context = {"session": session, "deletion": deletion, "items": items, "back_path": back_path}
    return templates.TemplateResponse(request, "recovery_delete.html", context)


def _existing_deletion(request: Request, deletion_id: int) -> DeletionInfo:
    deletion = next((found for found in _deletions(request).list_deletions() if found.id == deletion_id), None)
    if deletion is None:
        raise PageError(404, DELETION_GONE)

    return deletion


def _deletions(request: Request) -> DeletionsService:
    return request.app.state.deletions
