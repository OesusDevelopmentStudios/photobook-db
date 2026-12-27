# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import (
    COPYRIGHT_NAMESPACE,
    RATING_NAMESPACE,
    NamespaceInfo,
    TagName,
    TagSort,
    TagsService,
)
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/namespaces")

PAGE_SIZE = 100
SUGGESTIONS = 20
NAMESPACES_PATH = "/admin/namespaces"
RATINGS_PATH = "/admin/ratings"  # a page of their own, see ratings.py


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
        _tags(request).create_namespace(name, single_value)
    except Problem as problem:
        return _new_namespace_page(request, session, name, single_value, problem_message(problem), problem.status)

    return RedirectResponse(f"{NAMESPACES_PATH}?created=true", status_code=303)


@router.get("/{name}/delete", response_class=HTMLResponse)
def confirm_deletion(request: Request, session: AdminPage, name: str) -> HTMLResponse:
    try:
        _tags(request).check_namespace_removable(name)
    except Problem as problem:
        return _list_page(request, session, error=problem_message(problem), status_code=problem.status)

    tag_count, media_count = _tags(request).namespace_usage(name)
    context = {"session": session, "name": name, "tag_count": tag_count, "media_count": media_count}
    return templates.TemplateResponse(request, "namespace_delete.html", context)


@router.post("/{name}/delete", response_class=HTMLResponse)
def delete_namespace(request: Request, session: AdminForm, name: str) -> Response:
    try:
        _tag_admin(request).delete_namespace(name)
    except Problem as problem:
        return _list_page(request, session, error=problem_message(problem), status_code=problem.status)

    return RedirectResponse(f"{NAMESPACES_PATH}?deleted=true", status_code=303)


@dataclass(frozen=True)
class PageNotes:
    error: str | None = None
    status_code: int = 200
    added: str | None = None  # a tag name, without its namespace
    renamed: str | None = None
    deleted: bool = False
    relayout_job: int | None = None


@dataclass(frozen=True)
class Renaming:
    tag_name: str
    new_tag: str


@router.get("/{name}/tags", response_class=HTMLResponse)
def namespace_tags_page(
    request: Request,
    session: AdminPage,
    name: str,
    search: str = "",
    cursor: str | None = None,
    sort: TagSort = TagSort.MOST_USED,
    added: str | None = None,
    renamed: str | None = None,
    deleted: bool = False,
    relayout_job: int | None = None,
) -> Response:
    if name == RATING_NAMESPACE:
        return RedirectResponse(RATINGS_PATH, status_code=303)

    notes = PageNotes(added=added, renamed=renamed, deleted=deleted, relayout_job=relayout_job)
    return tags_page(request, session, name, search, cursor, sort, notes)


@router.get("/{name}/suggestions")
def suggest_tags(
    request: Request, _session: AdminPage, name: str, typed: Annotated[str, Query(max_length=200)] = ""
) -> list[str]:
    """For tag-suggestions.js: names of the namespace's tags, most used first"""
    return tag_suggestions(request, name, typed)


@router.post("/{name}/tags", response_class=HTMLResponse)
def add_tag(request: Request, session: AdminForm, name: str, tag_name: Annotated[str, Form()]) -> Response:
    """A tag no media item has yet, so that it is suggested to users."""
    try:
        tag = _tag_admin(request).create_tag(f"{namespace_info(request, name).name}:{tag_name}")
    except Problem as problem:
        notes = PageNotes(error=problem_message(problem), status_code=problem.status)
        return tags_page(request, session, name, notes=notes, new_tag_name=tag_name)

    return RedirectResponse(f"{tags_path(tag.namespace)}?added={quote(tag.name)}", status_code=303)


def tags_path(namespace_name: str) -> str:
    return RATINGS_PATH if namespace_name == RATING_NAMESPACE else _tags_path(namespace_name)


def tag_path(tag: TagName) -> str:
    """A copyright tag by its name alone: it is the one tag of that name, whoever owns it."""
    name = tag.name if tag.namespace == COPYRIGHT_NAMESPACE else tag.name_with_owner()
    return f"{_tags_path(tag.namespace)}/{quote(name, safe='')}"


def _tags_path(namespace_name: str) -> str:
    return f"{NAMESPACES_PATH}/{quote(namespace_name, safe='')}/tags"


def tags_page(
    request: Request,
    session: AdminSession,
    name: str,
    search: str = "",
    cursor: str | None = None,
    sort: TagSort = TagSort.MOST_USED,
    notes: PageNotes = PageNotes(),
    new_tag_name: str = "",
    renaming: Renaming | None = None,
) -> HTMLResponse:
    namespace = namespace_info(request, name)
    try:
        page = _tags(request).tag_page(search.strip(), namespace.name, PAGE_SIZE, cursor=cursor, sort=sort)
    except Problem:
        raise PageError(404, "This page of tags does not exist (any more).") from None

    context = {
        "session": session,
        "of_albums": False,
        "namespaces_path": NAMESPACES_PATH,
        "namespace": namespace,
        "kind": tag_kind(namespace),
        "tags": [(match.tag, match.media_count, tag_path(match.tag)) for match in page.items],
        "tags_path": tags_path(namespace.name),
        "next_cursor": page.next_cursor,
        "cursor": cursor,
        "sort": sort,
        "search": search,
        "notes": notes,
        "new_tag_name": new_tag_name,
        "renaming": renaming,
        "admin_may_change": _tag_admin(request).may_change(namespace.name),
    }
    return templates.TemplateResponse(request, "namespace.html", context, status_code=notes.status_code)


def tag_suggestions(request: Request, namespace: str, typed: str = "") -> list[str]:
    page = _tags(request).tag_page(typed.strip(), namespace_info(request, namespace).name, SUGGESTIONS)
    return [match.tag.name_with_owner() for match in page.items]


def _tags(request: Request) -> TagsService:
    return request.app.state.tags


def _tag_admin(request: Request) -> TagAdmin:
    return request.app.state.tag_admin


def namespace_info(request: Request, name: str) -> NamespaceInfo:
    namespace = next((info for info in _tags(request).list_namespaces() if info.name == name), None)
    if namespace is None:
        raise PageError(404, "This namespace does not exist.")

    return namespace


def tag_kind(namespace: NamespaceInfo) -> str:
    """What the pages call its tags. Fixed values, e.g. the ratings: the only ones a photo or video may have."""
    return "tag" if namespace.allowed_values is None else "value"


def _list_page(
    request: Request,
    session: AdminSession,
    error: str | None = None,
    status_code: int = 200,
    created: bool = False,
    deleted: bool = False,
) -> HTMLResponse:
    context = {
        "session": session,
        "of_albums": False,
        "namespaces_path": NAMESPACES_PATH,
        "namespaces": [info for info in _tags(request).list_namespaces() if info.name != RATING_NAMESPACE],
        "error": error,
        "created": created,
        "deleted": deleted,
    }
    return templates.TemplateResponse(request, "namespaces.html", context, status_code=status_code)


def _new_namespace_page(
    request: Request,
    session: AdminSession,
    name: str = "",
    single_value: bool = False,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    context = {
        "session": session,
        "namespaces_path": NAMESPACES_PATH,
        "tagged": "photo or video",
        "name": name,
        "single_value": single_value,
        "error": error,
    }
    return templates.TemplateResponse(request, "namespace_new.html", context, status_code=status_code)
