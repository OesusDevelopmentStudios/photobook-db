# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Photos and videos that are nearly the same, as the tagger found them; only in the auto-tagging edition."""

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, HTMLResponse

from photobook_db.admin_web._media_files import browser_shows, file_response, thumbnail_response
from photobook_db.admin_web._session import AdminPage, PageError
from photobook_db.admin_web._tagging import tagger
from photobook_db.admin_web._templates import templates
from photobook_db.services.access import Restrictions
from photobook_db.services.duplicates import DuplicateSet
from photobook_db.services.media import MediaRecord
from photobook_db.services.previews import THUMBNAIL_SIZES
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/duplicates")

PAGE_SIZE = 100
MAX_THUMBNAILS = 6  # in a row of the table
NO_LONGER_ALIKE = "This photo or video has no duplicates any more."
NOT_FOUND = "This photo or video does not exist."


@router.get("", response_class=HTMLResponse)
def duplicates_page(request: Request, session: AdminPage, page: Annotated[int, Query(ge=1)] = 1) -> HTMLResponse:
    sets = _sets(request)
    pages = max(1, (len(sets) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)  # the last one may have emptied since
    context = {
        "session": session,
        "sets": sets[(page - 1) * PAGE_SIZE:page * PAGE_SIZE],
        "set_count": len(sets),
        "page": page,
        "pages": pages,
        "max_thumbnails": MAX_THUMBNAILS,
    }
    return templates.TemplateResponse(request, "duplicates.html", context)


@router.get("/{media_id}", response_class=HTMLResponse)
def duplicate_set_page(request: Request, session: AdminPage, media_id: Int64) -> HTMLResponse:
    """The set this photo or video is in, side by side"""
    sets = _sets(request)
    index = next((index for index, one in enumerate(sets) if media_id in one.media_ids), None)
    if index is None:
        raise PageError(404, NO_LONGER_ALIKE)

    media = request.app.state.media.get_media_list(sets[index].media_ids)
    context = {
        "session": session,
        "items": [(one, browser_shows(one)) for one in media],
        "likeness": sets[index].likeness,
        "position": index + 1,
        "set_count": len(sets),
        "previous": sets[index - 1].media_ids[0] if index > 0 else None,
        "next": sets[index + 1].media_ids[0] if index + 1 < len(sets) else None,
        "page": index // PAGE_SIZE + 1,
    }
    return templates.TemplateResponse(request, "duplicate_set.html", context)


@router.get("/media/{media_id}/file")
def media_file(request: Request, _session: AdminPage, media_id: Int64) -> FileResponse:
    return file_response(request, _existing_media(request, media_id))


@router.get("/media/{media_id}/thumbnail")
def media_thumbnail(
    request: Request, _session: AdminPage, media_id: Int64, size: int = THUMBNAIL_SIZES[0]
) -> FileResponse:
    return thumbnail_response(request, _existing_media(request, media_id), size)


def _likeness(value: float) -> str:
    """In percent, rounded down: 100% is only what the tagger cannot tell apart."""
    return f"{int(value * 1000) / 10:g}%"


def _playing_time(duration_ms: int) -> str:
    minutes, seconds = divmod(round(duration_ms / 1000), 60)
    return f"{minutes}:{seconds:02}"


templates.env.filters.update(likeness=_likeness, playing_time=_playing_time)


def _sets(request: Request) -> list[DuplicateSet]:
    tagger(request)  # else there is no such page
    return request.app.state.duplicates.list_sets()


def _existing_media(request: Request, media_id: int) -> MediaRecord:
    try:
        return request.app.state.media.get_visible_media(media_id, Restrictions([]))
    except Problem as problem:
        raise PageError(problem.status, NOT_FOUND) from None
