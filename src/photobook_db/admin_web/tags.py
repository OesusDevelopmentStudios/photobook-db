# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web.namespaces import PageNotes, Renaming, tag_path, tags_page, tags_path
from photobook_db.services.jobs import JobInfo
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import TagName, split_owner
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/namespaces/{namespace}/tags/{name}")


@router.post("/rename", response_class=HTMLResponse)
def rename_tag(
    request: Request,
    session: AdminForm,
    namespace: str,
    name: str,
    new_tag: Annotated[str, Form()],
    search: Annotated[str, Form()] = "",  # the page the row was on, to show it again afterwards
    cursor: Annotated[str, Form()] = "",
    confirmed: Annotated[bool, Form()] = False,  # a merge, after asking
) -> Response:
    old_tag = _tag(namespace, name)
    page_query = {"search": search} | ({"cursor": cursor} if cursor else {})
    try:
        new_tag_text = _in_namespace(request, namespace, new_tag)
        preview = None if confirmed else _tag_admin(request).merge_preview(old_tag, new_tag_text)
        if preview is not None:
            context = {
                "session": session,
                "preview": preview,
                "tag_path": tag_path(old_tag),
                "cancel_path": f"{tags_path(namespace)}?{urlencode(page_query)}",
                "new_tag": new_tag,
                "search": search,
                "cursor": cursor,
            }
            return templates.TemplateResponse(request, "tag_merge.html", context)

        renamed, job = _tag_admin(request).rename_tag(old_tag, new_tag_text, session.user.id)
    except Problem as problem:
        notes = PageNotes(error=problem_message(problem), status_code=problem.status)
        return tags_page(request, session, namespace, search, cursor or None, notes, renaming=Renaming(name, new_tag))

    # The page the row was on, so that the other tags stay in sight.
    target = f"{tags_path(renamed.namespace)}?{urlencode(page_query | {'renamed': str(renamed)})}"
    return RedirectResponse(_with_job(target, job), status_code=303)


@router.get("/delete", response_class=HTMLResponse)
def confirm_deletion(request: Request, session: AdminPage, namespace: str, name: str) -> HTMLResponse:
    tag = _tag(namespace, name)
    media_count = request.app.state.tags.media_count(tag)
    if media_count is None:
        raise PageError(404, "This tag does not exist (any more).")

    context = {
        "session": session,
        "tag": tag,
        "tag_path": tag_path(tag),
        "tags_path": tags_path(namespace),
        "media_count": media_count,
        "fixed": namespace in request.app.state.tags.fixed_values(),
    }
    return templates.TemplateResponse(request, "tag_delete.html", context)


@router.post("/delete")
def delete_tag(request: Request, session: AdminForm, namespace: str, name: str) -> RedirectResponse:
    try:
        job = _tag_admin(request).delete_tag(_tag(namespace, name), session.user.id)
    except Problem as problem:
        if problem.status == 404:
            raise PageError(404, "This tag does not exist (any more).") from None

        raise PageError(problem.status, problem_message(problem)) from None

    return RedirectResponse(_with_job(f"{tags_path(namespace)}?deleted=true", job), status_code=303)


def _tag(namespace: str, name_in_path: str) -> TagName:
    """The path holds the owner too, as tag_path() writes it: hero@sample_studio."""
    return TagName(namespace, *split_owner(name_in_path))


def _in_namespace(request: Request, namespace: str, typed: str) -> str:
    """In the page's namespace; one typed before the name is kept, so that another namespace is refused."""
    prefix, separator, _name = typed.strip().partition(":")
    if separator and prefix.strip().lower() in request.app.state.tags.namespace_names():
        return typed

    return f"{namespace}:{typed}"


def _tag_admin(request: Request) -> TagAdmin:
    return request.app.state.tag_admin


def _with_job(target: str, job: JobInfo | None) -> str:
    return target if job is None else f"{target}&relayout_job={job.id}"
