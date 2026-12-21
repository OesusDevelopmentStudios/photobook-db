# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The ratings in their order. Each has a tag page too (see tags.py), for its name, implications and deletion."""

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web.namespaces import RATINGS_PATH, tag_path
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import RATING_NAMESPACE
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/ratings")


@router.get("", response_class=HTMLResponse)
def ratings_page(
    request: Request,
    session: AdminPage,
    added: str | None = None,
    renamed: str | None = None,
    deleted: bool = False,
    relayout_job: int | None = None,
) -> HTMLResponse:
    return _page(request, session, added=added, renamed=renamed, deleted=deleted, relayout_job=relayout_job)


@router.post("", response_class=HTMLResponse)
def add_rating(request: Request, session: AdminForm, name: Annotated[str, Form()]) -> Response:
    """The strictest, until it is moved."""
    try:
        rating = _tag_admin(request).create_tag(f"{RATING_NAMESPACE}:{name}")
    except Problem as problem:
        return _page(request, session, problem, typed=name)

    return RedirectResponse(f"{RATINGS_PATH}?added={quote(rating.name)}", status_code=303)


@router.post("/order", response_class=HTMLResponse)
def order_ratings(
    request: Request,
    session: AdminForm,
    rating: Annotated[list[str], Form()],  # all of them, as the page has them now
    up: Annotated[str | None, Form()] = None,  # one to move by a place, from its button
    down: Annotated[str | None, Form()] = None,
    confirmed: Annotated[bool, Form()] = False,
) -> Response:
    """Asks first if a user would see more."""
    order = _moved(_moved(rating, up, -1), down, 1)
    try:
        newly_visible = _tag_admin(request).order_ratings(order, confirmed)
    except Problem as problem:
        return _page(request, session, problem)

    if newly_visible:
        context = {"session": session, "order": order, "newly_visible": newly_visible}
        return templates.TemplateResponse(request, "rating_order.html", context)

    return RedirectResponse(RATINGS_PATH, status_code=303)


def _moved(order: list[str], name: str | None, places: int) -> list[str]:
    if name not in order:
        return order

    rest = [other for other in order if other != name]
    rest.insert(max(order.index(name) + places, 0), name)
    return rest


def _page(
    request: Request, session: AdminSession, problem: Problem | None = None, typed: str = "", **notes: object
) -> HTMLResponse:
    tags, access = request.app.state.tags, request.app.state.access
    limited: dict[str, list[str]] = {}
    for user in request.app.state.auth.list_users():
        limited.setdefault(access.limits(user.id).max_rating, []).append(user.username)

    context = {
        "session": session,
        "ratings": [(count, tag_path(count.tag)) for count in tags.media_counts(tags.ratings())],
        "limited": limited,
        "error": None if problem is None else problem_message(problem),
        "typed": typed,
        "notes": {"added": None, "renamed": None, "deleted": False, "relayout_job": None} | notes,
    }
    status_code = 200 if problem is None else problem.status
    return templates.TemplateResponse(request, "ratings.html", context, status_code=status_code)


def _tag_admin(request: Request) -> TagAdmin:
    return request.app.state.tag_admin
