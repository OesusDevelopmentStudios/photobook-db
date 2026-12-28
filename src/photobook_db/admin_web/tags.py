# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web.namespaces import (
    PageNotes,
    Renaming,
    namespace_info,
    tag_kind,
    tag_path,
    tag_suggestions,
    tags_page,
    tags_path,
)
from photobook_db.services.jobs import JobInfo
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import (
    COPYRIGHT_NAMESPACE,
    RATING_NAMESPACE,
    TagName,
    TagSort,
    implied_tags,
    split_owner,
)
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/namespaces/{namespace}/tags/{name}")


@router.get("", response_class=HTMLResponse)
def tag_page(
    request: Request,
    session: AdminPage,
    namespace: str,
    name: str,
    renamed_from: str | None = None,
    implied: str | None = None,  # a tag it implies now
    unimplied: str | None = None,  # one it no longer implies
    relayout_job: int | None = None,
) -> HTMLResponse:
    notes = TagNotes(renamed_from=renamed_from, implied=implied, unimplied=unimplied, relayout_job=relayout_job)
    return _tag_page(request, session, _tag(request, namespace, name), notes)


@router.post("/implications", response_class=HTMLResponse)
def add_implication(
    request: Request,
    session: AdminForm,
    namespace: str,
    name: str,
    implied: Annotated[str, Form()],
    implied_namespace: Annotated[str, Form()],
) -> Response:
    """Every item with the tag gets the implied tag, now and from now on."""
    tag = _tag(request, namespace, name)
    implied_in = namespace_info(request, implied_namespace).name
    implied_text = _in_namespace(request, implied_in, implied)
    try:
        job = _tag_admin(request).add_implication(tag, implied_text, session.user.id)
        implied_tag = request.app.state.tags.parse_tag(implied_text)
    except Problem as problem:
        return _tag_page(request, session, tag, _refused(problem), typed_implied=implied, implied_namespace=implied_in)

    target = f"{tag_path(tag)}?{urlencode({'implied': str(implied_tag)})}"
    return RedirectResponse(_with_job(target, job), status_code=303)


@router.post("/implications/remove", response_class=HTMLResponse)
def remove_implication(
    request: Request, session: AdminForm, namespace: str, name: str, implied: Annotated[str, Form()]
) -> Response:
    """The items keep their tags."""
    tag = _tag(request, namespace, name)
    try:
        implied_tag = request.app.state.tags.parse_tag(implied)
        _tag_admin(request).remove_implication(tag, implied_tag)
    except Problem as problem:
        return _tag_page(request, session, tag, _refused(problem))

    return RedirectResponse(f"{tag_path(tag)}?{urlencode({'unimplied': str(implied_tag)})}", status_code=303)


@router.post("/rename", response_class=HTMLResponse)
def rename_tag(
    request: Request,
    session: AdminForm,
    namespace: str,
    name: str,
    new_tag: Annotated[str, Form()],
    search: Annotated[str, Form()] = "",  # the page the row was on, to show it again afterwards
    cursor: Annotated[str, Form()] = "",
    sort: Annotated[TagSort, Form()] = TagSort.MOST_USED,
    confirmed: Annotated[bool, Form()] = False,  # a merge, after asking
    from_tag_page: Annotated[bool, Form()] = False,  # else from the namespace's list
) -> Response:
    old_tag = _tag(request, namespace, name)
    page_query = {"search": search}
    if sort != TagSort.MOST_USED:
        page_query["sort"] = sort
    if cursor:
        page_query["cursor"] = cursor

    list_path = f"{tags_path(namespace)}?{urlencode(page_query)}"
    try:
        new_tag_text = _in_namespace(request, namespace, new_tag)
        preview = None if confirmed else _tag_admin(request).merge_preview(old_tag, new_tag_text)
        if preview is not None:
            context = {
                "session": session,
                "preview": preview,
                "tag_path": tag_path(old_tag),
                "cancel_path": tag_path(old_tag) if from_tag_page else list_path,
                "new_tag": new_tag,
                "search": search,
                "cursor": cursor,
                "sort": sort,
                "from_tag_page": from_tag_page,
            }
            return templates.TemplateResponse(request, "tag_merge.html", context)

        renamed, job = _tag_admin(request).rename_tag(old_tag, new_tag_text, session.user.id)
    except Problem as problem:
        if from_tag_page or namespace == RATING_NAMESPACE:
            return _tag_page(request, session, old_tag, _refused(problem), typed=new_tag)

        notes = PageNotes(error=problem_message(problem), status_code=problem.status)
        renaming = Renaming(name, new_tag)
        return tags_page(request, session, namespace, search, cursor or None, sort, notes, renaming=renaming)

    if from_tag_page:
        target = f"{tag_path(renamed)}?{urlencode({'renamed_from': str(old_tag)})}"
    else:  # the page the row was on, so that the other tags stay in sight
        target = f"{tags_path(renamed.namespace)}?{urlencode(page_query | {'renamed': str(renamed)})}"
    return RedirectResponse(_with_job(target, job), status_code=303)


@router.post("/owner", response_class=HTMLResponse)
def set_owner(
    request: Request,
    session: AdminForm,
    namespace: str,
    name: str,
    owner: Annotated[str, Form()] = "",  # empty: remove the owner
    confirmed: Annotated[bool, Form()] = False,
) -> Response:
    """For every item with the tag, as a rename to name@owner (or the name alone), after asking. A copyright tag gets
    the owner itself."""
    tag = _tag(request, namespace, name)
    new_owner = owner.strip() or None
    new_tag_text = str(TagName(tag.namespace, tag.name, new_owner))
    tags = request.app.state.tags
    try:
        if not confirmed:
            if tag.namespace == COPYRIGHT_NAMESPACE:
                preview = None
                new_tag = _tag_admin(request).checked_copyright_owner(tag, new_owner)
            else:
                preview = _tag_admin(request).merge_preview(tag, new_tag_text)  # also checks the owner
                new_tag = tags.parse_tag(new_tag_text)
            if new_tag == tag:
                return RedirectResponse(tag_path(tag), status_code=303)

            context = {
                "session": session,
                "tag": tag,
                "new_tag": new_tag,
                "preview": preview,
                "media_count": tags.media_count(tag),
                "owner_is_new": new_tag.owner is not None and not tags.tag_exists(_owner_tag(new_tag.owner)),
                "owner": owner,
                "tag_path": tag_path(tag),
            }
            return templates.TemplateResponse(request, "tag_owner.html", context)

        renamed, job = _tag_admin(request).set_owner(tag, new_owner, session.user.id)
    except Problem as problem:
        return _tag_page(request, session, tag, _refused(problem), typed_owner=owner)

    target = f"{tag_path(renamed)}?{urlencode({'renamed_from': str(tag)})}"
    return RedirectResponse(_with_job(target, job), status_code=303)


@router.get("/delete", response_class=HTMLResponse)
def confirm_deletion(request: Request, session: AdminPage, namespace: str, name: str) -> HTMLResponse:
    tag = _tag(request, namespace, name)
    media_count = request.app.state.tags.media_count(tag)
    if media_count is None:
        raise PageError(404, "This tag does not exist (any more).")

    next_rating = None
    if tag.namespace == RATING_NAMESPACE:
        try:
            next_rating, _stricter = _tag_admin(request).rating_after(tag)
        except Problem as problem:
            return _tag_page(request, session, tag, _refused(problem))

    context = {
        "session": session,
        "tag": tag,
        "tag_path": tag_path(tag),
        "media_count": media_count,
        "kind": tag_kind(namespace_info(request, tag.namespace)),
        "next_rating": next_rating,
    }
    return templates.TemplateResponse(request, "tag_delete.html", context)


@router.post("/delete")
def delete_tag(request: Request, session: AdminForm, namespace: str, name: str) -> RedirectResponse:
    try:
        job = _tag_admin(request).delete_tag(_tag(request, namespace, name), session.user.id)
    except Problem as problem:
        if problem.status == 404:
            raise PageError(404, "This tag does not exist (any more).") from None

        raise PageError(problem.status, problem_message(problem)) from None

    return RedirectResponse(_with_job(f"{tags_path(namespace)}?deleted=true", job), status_code=303)


@dataclass(frozen=True)
class TagNotes:
    """What the tag page says above its sections: an error, or what has just changed."""

    error: str | None = None
    status_code: int = 200
    renamed_from: str | None = None
    implied: str | None = None
    unimplied: str | None = None
    relayout_job: int | None = None


def _refused(problem: Problem) -> TagNotes:
    return TagNotes(problem_message(problem), problem.status)


def _tag_page(
    request: Request,
    session: AdminSession,
    tag: TagName,
    notes: TagNotes = TagNotes(),
    typed: str | None = None,
    typed_owner: str = "",
    typed_implied: str = "",
    implied_namespace: str | None = None,
) -> HTMLResponse:
    tags = request.app.state.tags
    media_count = tags.media_count(tag)
    if media_count is None:
        raise PageError(404, "This tag does not exist (any more).")

    owned = None
    owner_names = tags.owner_names()
    owned_owners: list[TagName] = []  # a copyright tag that owns some has no owner: two levels
    if tag.namespace == COPYRIGHT_NAMESPACE:
        owned = [(count, tag_path(count.tag)) for count in tags.media_counts(tags.owned_tags(tag.name))]
        owned_owners = [count.tag for count, _path in owned if count.tag.namespace == COPYRIGHT_NAMESPACE]
        # Only owners it may have: not itself, nor one that has an owner
        with_owners = tags.copyright_owners()
        owner_names = [name for name in owner_names if name != tag.name and name not in with_owners]

    implications = tags.implications()
    implies = implications.get(tag, [])
    namespace = namespace_info(request, tag.namespace)
    takes_implications = _tag_admin(request).takes_implications
    implied_in = implied_namespace or tag.namespace
    further = [found for found in implied_tags([tag], implications) if found not in implies]
    context = {
        "session": session,
        "tag": tag,
        "namespace": namespace,
        "kind": tag_kind(namespace),
        "tag_path": tag_path(tag),
        "tags_path": tags_path(tag.namespace),
        "media_count": media_count,
        "notes": notes,
        "new_tag": tag.name_with_owner() if typed is None else typed,
        "admin_may_change": _tag_admin(request).may_change(tag.namespace),
        "owners_allowed": tag.namespace in tags.namespaces_with_owners() and not owned_owners,
        "owner_names": owner_names,
        "owner_path": None if tag.owner is None else tag_path(_owner_tag(tag.owner)),
        "typed_owner": typed_owner,
        "owned": owned,
        "takes_implications": takes_implications(tag.namespace),
        "implied_namespaces": [info.name for info in tags.list_namespaces() if takes_implications(info.name)],
        "implied_namespace": implied_in,
        "suggestions": tag_suggestions(request, implied_in),
        "implies": [(implied, tag_path(implied)) for implied in implies],
        "implied_further": [(implied, tag_path(implied)) for implied in further],
        "implied_by": [(implying, tag_path(implying)) for implying, found in implications.items() if tag in found],
        "typed_implied": typed_implied,
    }
    return templates.TemplateResponse(request, "tag.html", context, status_code=notes.status_code)


def _owner_tag(owner: str) -> TagName:
    return TagName(COPYRIGHT_NAMESPACE, owner)


def _tag(request: Request, namespace: str, name_in_path: str) -> TagName:
    """The path holds the owner too, as tag_path() writes it: hero@sample_studio; a copyright tag's is its own."""
    tag = TagName(namespace, *split_owner(name_in_path))
    return request.app.state.tags.with_stored_owners([tag])[0]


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
