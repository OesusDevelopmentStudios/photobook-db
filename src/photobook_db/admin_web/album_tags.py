# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The albums' namespaces and tags: apart from the media's, and simpler, without owners, implications and folders."""

from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web.namespaces import PageNotes, Renaming
from photobook_db.services.albums import AlbumNamespaceInfo, AlbumTagAdmin
from photobook_db.services.tags import TagName, TagSort
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/album-tags")

ALBUM_TAGS_PATH = "/admin/album-tags"


@router.get("", response_class=HTMLResponse)
def namespaces_page(
    request: Request, session: AdminPage, created: bool = False, deleted: bool = False
) -> HTMLResponse:
    return _list_page(request, session, created=created, deleted=deleted)


@router.get("/new", response_class=HTMLResponse)
def new_namespace_page(request: Request, session: AdminPage) -> HTMLResponse:
    return _new_namespace_page(request, session)


@router.post("/new", response_class=HTMLResponse)
def create_namespace(
    request: Request,
    session: AdminForm,
    name: Annotated[str, Form()],
    single_value: Annotated[bool, Form()] = False,
) -> Response:
    try:
        _admin(request).create_namespace(name, single_value)
    except Problem as problem:
        return _new_namespace_page(request, session, name, single_value, problem)

    return RedirectResponse(f"{ALBUM_TAGS_PATH}?created=true", status_code=303)


@router.get("/{namespace}/delete", response_class=HTMLResponse)
def confirm_namespace_deletion(request: Request, session: AdminPage, namespace: str) -> HTMLResponse:
    try:
        _admin(request).check_removable(namespace)
    except Problem as problem:
        return _list_page(request, session, problem)

    tag_count, album_count = _admin(request).namespace_use(namespace)
    context = {"session": session, "name": namespace, "tag_count": tag_count, "album_count": album_count}
    return templates.TemplateResponse(request, "album_namespace_delete.html", context)


@router.post("/{namespace}/delete", response_class=HTMLResponse)
def delete_namespace(request: Request, session: AdminForm, namespace: str) -> Response:
    try:
        _admin(request).delete_namespace(namespace)
    except Problem as problem:
        return _list_page(request, session, problem)

    return RedirectResponse(f"{ALBUM_TAGS_PATH}?deleted=true", status_code=303)


@router.get("/{namespace}/tags", response_class=HTMLResponse)
def tags_page(
    request: Request,
    session: AdminPage,
    namespace: str,
    search: str = "",
    sort: TagSort = TagSort.MOST_USED,
    added: str | None = None,
    renamed: str | None = None,
    deleted: bool = False,
) -> HTMLResponse:
    notes = PageNotes(added=added, renamed=renamed, deleted=deleted)
    return _tags_page(request, session, namespace, search, sort, notes)


@router.post("/{namespace}/tags", response_class=HTMLResponse)
def add_tag(request: Request, session: AdminForm, namespace: str, tag_name: Annotated[str, Form()]) -> Response:
    try:
        tag = _admin(request).create_tag(namespace, tag_name)
    except Problem as problem:
        return _tags_page(request, session, namespace, notes=_refusal(problem), new_tag_name=tag_name)

    return RedirectResponse(f"{_tags_path(namespace)}?{urlencode({'added': tag.name})}", status_code=303)


@router.post("/{namespace}/tags/{name}/rename", response_class=HTMLResponse)
def rename_tag(
    request: Request,
    session: AdminForm,
    namespace: str,
    name: str,
    new_tag: Annotated[str, Form()],
    search: Annotated[str, Form()] = "",  # the list as it was, to show it again afterwards
    sort: Annotated[TagSort, Form()] = TagSort.MOST_USED,
    confirmed: Annotated[bool, Form()] = False,  # a merge, after asking
) -> Response:
    old_tag = TagName(namespace, name)
    list_query = {"search": search, "sort": sort.value}
    try:
        wanted = _admin(request).checked_new_tag(old_tag, new_tag)
        new_count = _admin(request).album_count(wanted)
        if new_count is not None and wanted != old_tag and not confirmed:
            context = {
                "session": session,
                "old": old_tag,
                "new": wanted,
                "old_count": _admin(request).album_count(old_tag),
                "new_count": new_count,
                "tag_path": _tag_path(old_tag),
                "cancel_path": f"{_tags_path(namespace)}?{urlencode(list_query)}",
                "search": search,
                "sort": sort,
            }
            return templates.TemplateResponse(request, "album_tag_merge.html", context)

        renamed = _admin(request).rename_tag(old_tag, new_tag)
    except Problem as problem:
        renaming = Renaming(name, new_tag)
        return _tags_page(request, session, namespace, search, sort, _refusal(problem), renaming=renaming)

    if renamed != old_tag:
        list_query["renamed"] = str(renamed)

    return RedirectResponse(f"{_tags_path(namespace)}?{urlencode(list_query)}", status_code=303)


@router.get("/{namespace}/tags/{name}/delete", response_class=HTMLResponse)
def confirm_tag_deletion(request: Request, session: AdminPage, namespace: str, name: str) -> HTMLResponse:
    tag = TagName(namespace, name)
    album_count = _admin(request).album_count(tag)
    if album_count is None:
        raise _no_such_tag()

    context = {
        "session": session,
        "tag": tag,
        "kind": _kind(_namespace(request, namespace)),
        "album_count": album_count,
        "tag_path": _tag_path(tag),
        "tags_path": _tags_path(namespace),
    }
    return templates.TemplateResponse(request, "album_tag_delete.html", context)


@router.post("/{namespace}/tags/{name}/delete")
def delete_tag(request: Request, session: AdminForm, namespace: str, name: str) -> RedirectResponse:
    try:
        _admin(request).delete_tag(TagName(namespace, name))
    except Problem as problem:
        if problem.status == 404:
            raise _no_such_tag() from None

        raise PageError(problem.status, problem_message(problem)) from None

    return RedirectResponse(f"{_tags_path(namespace)}?deleted=true", status_code=303)


def _tags_path(namespace: str) -> str:
    return f"{ALBUM_TAGS_PATH}/{quote(namespace, safe='')}/tags"


def _tag_path(tag: TagName) -> str:
    return f"{_tags_path(tag.namespace)}/{quote(tag.name, safe='')}"


def _admin(request: Request) -> AlbumTagAdmin:
    return request.app.state.album_tag_admin


def _namespace(request: Request, name: str) -> AlbumNamespaceInfo:
    try:
        return _admin(request).namespace(name)
    except Problem:
        raise PageError(404, "This namespace does not exist.") from None


def _no_such_tag() -> PageError:
    return PageError(404, "This tag does not exist (any more).")


def _refusal(problem: Problem) -> PageNotes:
    return PageNotes(error=problem_message(problem), status_code=problem.status)


def _kind(namespace: AlbumNamespaceInfo) -> str:
    """What the pages call its tags. Fixed values, as the categories, are the only ones an album may have."""
    return "tag" if namespace.allowed_values is None else "value"


def _list_page(
    request: Request,
    session: AdminSession,
    problem: Problem | None = None,
    created: bool = False,
    deleted: bool = False,
) -> HTMLResponse:
    context = {
        "session": session,
        "of_albums": True,
        "namespaces_path": ALBUM_TAGS_PATH,
        "namespaces": request.app.state.albums.namespaces(),
        "error": None if problem is None else problem_message(problem),
        "created": created,
        "deleted": deleted,
    }
    status_code = 200 if problem is None else problem.status
    return templates.TemplateResponse(request, "namespaces.html", context, status_code=status_code)


def _new_namespace_page(
    request: Request,
    session: AdminSession,
    name: str = "",
    single_value: bool = False,
    problem: Problem | None = None,
) -> HTMLResponse:
    context = {
        "session": session,
        "namespaces_path": ALBUM_TAGS_PATH,
        "tagged": "album",
        "name": name,
        "single_value": single_value,
        "error": None if problem is None else problem_message(problem),
    }
    status_code = 200 if problem is None else problem.status
    return templates.TemplateResponse(request, "namespace_new.html", context, status_code=status_code)


def _tags_page(
    request: Request,
    session: AdminSession,
    name: str,
    search: str = "",
    sort: TagSort = TagSort.MOST_USED,
    notes: PageNotes = PageNotes(),
    new_tag_name: str = "",
    renaming: Renaming | None = None,
) -> HTMLResponse:
    namespace = _namespace(request, name)
    context = {
        "session": session,
        "of_albums": True,
        "namespaces_path": ALBUM_TAGS_PATH,
        "namespace": namespace,
        "kind": _kind(namespace),
        "tags": [(use.tag, use.album_count, _tag_path(use.tag)) for use in _admin(request).tags(name, search, sort)],
        "tags_path": _tags_path(name),
        "next_cursor": None,  # all on one page
        "cursor": None,
        "sort": sort,
        "search": search,
        "notes": notes,
        "new_tag_name": new_tag_name,
        "renaming": renaming,
        "admin_may_change": namespace.user_editable,
    }
    return templates.TemplateResponse(request, "namespace.html", context, status_code=notes.status_code)
