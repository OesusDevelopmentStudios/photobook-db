# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Photos and videos that are nearly the same, as the tagger found them, to be merged, removed, linked as variants
or said to be different; only in the auto-tagging edition."""

from dataclasses import replace
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from photobook_db.admin_web._media_files import browser_shows, file_response, thumbnail_response
from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._tagging import tagger
from photobook_db.admin_web._templates import templates
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import UserInfo
from photobook_db.services.duplicates import DuplicateSet
from photobook_db.services.media import MediaRecord
from photobook_db.services.previews import THUMBNAIL_SIZES
from photobook_db.services.tags import TagName
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/duplicates")

PAGE_SIZE = 100
MAX_THUMBNAILS = 6  # in a row of the table
NO_LONGER_ALIKE = "This photo or video has no duplicates any more."
NOTHING_TO_UNDO = "This was undone already."
NOT_FOUND = "This photo or video does not exist."

Decision = Literal["merged", "removed", "linked", "different"]
Shown = Annotated[list[Int64], Form()]  # the whole set as the page showed it: only that was decided about

CHOICE_FIELD = "value-"  # and the namespace


async def _choices(request: Request) -> dict[str, str]:
    """By namespace, from a form with a field for each"""
    fields = (await request.form()).items()
    return {
        name.removeprefix(CHOICE_FIELD): value
        for name, value in fields
        if name.startswith(CHOICE_FIELD) and isinstance(value, str)
    }


@router.get("", response_class=HTMLResponse)
def duplicates_page(
    request: Request,
    session: AdminPage,
    page: Annotated[int, Query(ge=1)] = 1,
    done: Decision | None = None,
    media: Int64 | None = None,
) -> HTMLResponse:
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
        "decided": _decided(request, done, media),
    }
    return templates.TemplateResponse(request, "duplicates.html", context)


@router.get("/{media_id}", response_class=HTMLResponse)
def duplicate_set_page(
    request: Request,
    session: AdminPage,
    media_id: Int64,
    done: Decision | None = None,
    media: Int64 | None = None,
) -> HTMLResponse:
    """The set this photo or video is in, side by side. done, media: what was decided on the page before"""
    sets = _sets(request)
    index = _index_of(sets, media_id)
    records = request.app.state.media.get_media_list(sets[index].media_ids)
    context = {
        "session": session,
        "items": [(one, browser_shows(one)) for one in records],
        "likeness": sets[index].likeness,
        "position": index + 1,
        "set_count": len(sets),
        "previous": sets[index - 1].media_ids[0] if index > 0 else None,
        "next": sets[index + 1].media_ids[0] if index + 1 < len(sets) else None,
        "page": index // PAGE_SIZE + 1,
        "decided": _decided(request, done, media),
    }
    return templates.TemplateResponse(request, "duplicate_set.html", context)


@router.post("/{media_id}/merge", response_model=None)
def merge(
    request: Request,
    session: AdminForm,
    media_id: Int64,
    shown: Shown,
    choices: Annotated[dict[str, str], Depends(_choices)],
) -> HTMLResponse | RedirectResponse:
    """The others into this one. Asks first where they differ in a namespace with one value per item."""
    sets = _sets(request)
    index = _index_of(sets, media_id)
    others = _others(sets[index], media_id, shown)
    state = request.app.state
    differing = state.media.differing_values(media_id, others)
    chosen = {
        namespace: value for namespace, values in differing.items()
        for value in values if str(value) == choices.get(namespace)
    }
    if len(chosen) < len(differing):
        return _merge_question(request, session, media_id, others, differing)

    groups = [state.variants.variants_of(one, Restrictions([])) for one in (media_id, *others)]
    try:
        state.media.merge_duplicates(media_id, others, chosen, _as_deleting(session))
    except Problem as problem:
        raise PageError(problem.status, problem_message(problem)) from None

    state.variants.take_places(media_id, others, groups)
    return _next_set(request, sets, index, "merged", media_id)


@router.post("/{media_id}/remove")
def remove(request: Request, session: AdminForm, media_id: Int64) -> RedirectResponse:
    """Into Recovery, as if a user had deleted it; refused once it has no duplicate, so that one of them stays."""
    sets = _sets(request)
    index = _index_of(sets, media_id)
    request.app.state.deletions.delete_media([media_id], _as_deleting(session), Restrictions([]))
    return _next_set(request, sets, index, "removed", media_id)


@router.post("/{media_id}/link")
def link(request: Request, _session: AdminForm, media_id: Int64, shown: Shown) -> RedirectResponse:
    """The whole set as variants, this one first"""
    sets = _sets(request)
    index = _index_of(sets, media_id)
    request.app.state.variants.link([media_id, *_others(sets[index], media_id, shown)], Restrictions([]))
    return _next_set(request, sets, index, "linked", media_id)


@router.post("/{media_id}/different")
def different(request: Request, _session: AdminForm, media_id: Int64, shown: Shown) -> RedirectResponse:
    """From all others of the set"""
    sets = _sets(request)
    index = _index_of(sets, media_id)
    request.app.state.duplicates.mark_different(media_id, _others(sets[index], media_id, shown))
    return _next_set(request, sets, index, "different", media_id)


@router.post("/{media_id}/different/undo")
def undo_different(request: Request, _session: AdminForm, media_id: Int64) -> RedirectResponse:
    tagger(request)
    if not request.app.state.duplicates.undo_different(media_id):
        raise PageError(404, NOTHING_TO_UNDO)

    return RedirectResponse(f"/admin/duplicates/{media_id}", status_code=303)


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


def _as_deleting(session: AdminSession) -> UserInfo:
    """The permission to delete is for the app; here the admin always may."""
    return replace(session.user, may_delete_media=True)


def _merge_question(
    request: Request, session: AdminSession, media_id: int, others: list[int], differing: dict[str, list[TagName]]
) -> HTMLResponse:
    records = request.app.state.media.get_media_list([media_id, *others])
    context = {
        "session": session,
        "items": records,
        "choices": {
            namespace: [(value, [one for one in records if value in one.tags]) for value in values]
            for namespace, values in differing.items()
        },
        "choice_field": CHOICE_FIELD,
    }
    return templates.TemplateResponse(request, "duplicate_merge.html", context)


def _index_of(sets: list[DuplicateSet], media_id: int) -> int:
    index = next((index for index, one in enumerate(sets) if media_id in one.media_ids), None)
    if index is None:
        raise PageError(404, NO_LONGER_ALIKE)

    return index


def _others(one: DuplicateSet, media_id: int, shown: list[int]) -> list[int]:
    others = [other for other in one.media_ids if other != media_id and other in shown]
    if not others:
        raise PageError(409, NO_LONGER_ALIKE)

    return others


def _next_set(
    request: Request, before: list[DuplicateSet], index: int, done: Decision, media_id: int
) -> RedirectResponse:
    """What is left of the set just decided about; else the one that now has its place in the list, or the last."""
    sets = _sets(request)
    decided = set(before[index].media_ids)
    following = next((one for one in sets if decided.intersection(one.media_ids)), None)
    if following is None and sets:
        following = sets[min(index, len(sets) - 1)]

    path = "" if following is None else f"/{following.media_ids[0]}"
    return RedirectResponse(f"/admin/duplicates{path}?done={done}&media={media_id}", status_code=303)


def _decided(request: Request, done: Decision | None, media_id: int | None) -> tuple[Decision, MediaRecord] | None:
    """For the message on the next page; none if it was undone since."""
    if done is None or media_id is None:
        return None

    deletions = request.app.state.deletions
    try:
        record = deletions.get_deleted_media(media_id) if done == "removed" else _existing_media(request, media_id)
    except (Problem, PageError):
        return None

    return done, record


def _existing_media(request: Request, media_id: int) -> MediaRecord:
    try:
        return request.app.state.media.get_visible_media(media_id, Restrictions([]))
    except Problem as problem:
        raise PageError(problem.status, NOT_FOUND) from None
