# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The server's settings, a section at a time (`?section=`), each with a form of its own; Server is Server
Management, carried out by the host helper."""

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web._theme import PLASMA_ACCENT_COLORS
from photobook_db.services.importer import IMAGE_UPLOAD_LIMIT_RANGE, VIDEO_UPLOAD_LIMIT_RANGE
from photobook_db.services.server_management import ManagementState, RequestKind, ServerManagement
from photobook_db.services.server_settings import ServerSettings, SettingsChanges
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/settings")

MIB = 1024 * 1024
# The sidebar's order
SECTIONS = {"general": "General", "uploads": "Uploads", "library": "Library", "updates": "Updates", "server": "Server"}


@dataclass(frozen=True)
class SettingsForm:
    """What the forms show: the stored settings, or what was entered and refused."""

    path_template: str
    max_image_upload_mib: int
    max_video_upload_mib: int


@dataclass(frozen=True)
class ServerForm:
    """The Server section's fields: what the host helper reports, or what was entered and refused."""

    port: str
    library_dir: str
    data_dir: str


@dataclass(frozen=True)
class SentRequest:
    kind: RequestKind
    value: str
    new_address: str | None  # after a port change: this page at the new port, when the browser reaches it directly
    back_in: str | None  # after a move request: about how long the server is away, e.g. "25 minutes"


@router.get("", response_class=HTMLResponse)
def settings_page(
    request: Request,
    session: AdminPage,
    section: str = "general",
    saved: bool = False,
    relayout_job: int | None = None,
) -> HTMLResponse:
    if section not in SECTIONS:
        raise PageError(404, "There are no such settings.")

    return _page(request, session, section, _stored_form(request), saved=saved, relayout_job=relayout_job)


@router.post("/accent", response_class=HTMLResponse)
def save_accent_color(
    request: Request,
    session: AdminForm,
    accent_color: Annotated[str, Form()],
    custom_color: Annotated[str, Form()] = "",
) -> Response:
    """A swatch sends its colour; the custom colour's button sends "custom" and the colour field beside it."""
    color = custom_color if accent_color == "custom" else accent_color
    try:
        _server_settings(request).change(SettingsChanges(web_accent_color=color), session.user.id)
    except Problem as problem:
        return _refused(request, session, "general", _stored_form(request), problem)

    return RedirectResponse("/admin/settings?section=general&saved=true", status_code=303)


@router.post("/uploads", response_class=HTMLResponse)
def save_upload_limits(
    request: Request,
    session: AdminForm,
    max_image_upload_mib: Annotated[int, Form()],
    max_video_upload_mib: Annotated[int, Form()],
) -> Response:
    server_settings = _server_settings(request)
    stored = server_settings.current()
    changes = SettingsChanges(
        max_image_upload_bytes=_changed_limit(max_image_upload_mib, stored.max_image_upload_bytes),
        max_video_upload_bytes=_changed_limit(max_video_upload_mib, stored.max_video_upload_bytes),
    )
    try:
        server_settings.change(changes, session.user.id)
    except Problem as problem:
        form = SettingsForm(stored.path_template, max_image_upload_mib, max_video_upload_mib)
        return _refused(request, session, "uploads", form, problem)

    return RedirectResponse("/admin/settings?section=uploads&saved=true", status_code=303)


@router.post("/library", response_class=HTMLResponse)
def save_path_template(request: Request, session: AdminForm, path_template: Annotated[str, Form()]) -> Response:
    try:
        _settings, relayout_job = _server_settings(request).change(
            SettingsChanges(path_template=path_template), session.user.id
        )
    except Problem as problem:
        form = SettingsForm(path_template, *_stored_limits_mib(request))
        return _refused(request, session, "library", form, problem)

    target = "/admin/settings?section=library&saved=true"
    if relayout_job is not None:
        target += f"&relayout_job={relayout_job.id}"

    return RedirectResponse(target, status_code=303)


@router.post("/updates")
def save_update_check(
    request: Request, _session: AdminForm, update_check: Annotated[bool, Form()] = False  # unticked: not sent
) -> RedirectResponse:
    request.app.state.updates.set_enabled(update_check)
    return RedirectResponse("/admin/settings?section=updates&saved=true", status_code=303)


@router.post("/updates/update", response_class=HTMLResponse)
def update_server(
    request: Request,
    session: AdminForm,
    password: Annotated[str, Form()],
    new_line_confirmed: Annotated[bool, Form()] = False,  # unticked: not sent
) -> HTMLResponse:
    """To the release the update check found, never to one a form names."""
    available = request.app.state.updates.available_update()
    try:
        if available is None:
            raise Problem(
                409, "no_update_available", "No newer release", "The update check knows of no newer photobook-db."
            )
        if not available.same_line and not new_line_confirmed:
            raise Problem(
                422,
                "validation_error",
                "Invalid request",
                "The request body or parameters are invalid.",
                errors=[{"field": "confirmation", "message": "Tick that the apps need their new version too"}],
            )
        request.app.state.auth.confirm_password(session.user.id, password)
        _server_management(request).request_update(available.version)
    except Problem as problem:
        return _refused(request, session, "updates", _stored_form(request), problem)

    sent = SentRequest(RequestKind.UPDATE, available.version, None, None)
    return _page(request, session, "updates", _stored_form(request), sent=sent)


@router.post("/server/port", response_class=HTMLResponse)
def change_port(
    request: Request, session: AdminForm, port: Annotated[int, Form()], password: Annotated[str, Form()]
) -> HTMLResponse:
    stored = _stored_server_form(_server_management(request).current())
    entered = ServerForm(str(port), stored.library_dir, stored.data_dir)
    return _send_to_helper(
        request, session, password, entered, RequestKind.PORT, str(port), lambda helper: helper.request_port(port)
    )


@router.post("/server/library", response_class=HTMLResponse)
def move_library(
    request: Request, session: AdminForm, folder: Annotated[str, Form()], password: Annotated[str, Form()]
) -> HTMLResponse:
    stored = _stored_server_form(_server_management(request).current())
    entered = ServerForm(stored.port, folder, stored.data_dir)
    return _send_to_helper(
        request, session, password, entered, RequestKind.LIBRARY_DIR, folder.strip(),
        lambda helper: helper.request_folder(RequestKind.LIBRARY_DIR, folder),
    )


@router.post("/server/database", response_class=HTMLResponse)
def move_database(
    request: Request, session: AdminForm, folder: Annotated[str, Form()], password: Annotated[str, Form()]
) -> HTMLResponse:
    stored = _stored_server_form(_server_management(request).current())
    entered = ServerForm(stored.port, stored.library_dir, folder)
    return _send_to_helper(
        request, session, password, entered, RequestKind.DATA_DIR, folder.strip(),
        lambda helper: helper.request_folder(RequestKind.DATA_DIR, folder),
    )


def _send_to_helper(
    request: Request,
    session: AdminSession,
    password: str,
    entered: ServerForm,
    kind: RequestKind,
    value: str,
    send: Callable[[ServerManagement], str],
) -> HTMLResponse:
    """Answered with the page itself, not a redirect: the server may restart before a browser could follow one."""
    management = _server_management(request)
    port_before = _unit_port(management.current())
    back_in = None if kind == RequestKind.PORT else _rough_duration(management.move_estimate(kind))  # before it moves
    try:
        request.app.state.auth.confirm_password(session.user.id, password)
        send(management)
    except Problem as problem:
        return _page(
            request, session, "server", _stored_form(request), error=problem_message(problem), server_form=entered,
            status_code=problem.status,
        )

    new_address = None
    browser_port = request.url.port or (443 if request.url.scheme == "https" else 80)
    if kind == RequestKind.PORT and browser_port == port_before:  # not through a proxy on another port
        new_address = str(request.url.replace(port=int(value), path="/admin/settings", query="section=server"))
    sent = SentRequest(kind, value, new_address, back_in)
    return _page(request, session, "server", _stored_form(request), sent=sent)


def _rough_duration(duration: timedelta) -> str:
    """Rounded up: whole minutes, above an hour 5 minutes at a time."""
    minutes = max(1, math.ceil(duration.total_seconds() / 60))
    if minutes < 60:
        return "1 minute" if minutes == 1 else f"{minutes} minutes"

    hours, rest = divmod(5 * math.ceil(minutes / 5), 60)
    text = "1 hour" if hours == 1 else f"{hours} hours"
    return text if rest == 0 else f"{text} {rest} minutes"


def _server_management(request: Request) -> ServerManagement:
    return request.app.state.server_management


def _unit_port(state: ManagementState) -> int | None:
    unit = state.status.unit if state.status is not None else None
    return None if unit is None else unit.port


def _stored_server_form(state: ManagementState) -> ServerForm:
    unit = state.status.unit if state.status is not None else None
    if unit is None:
        return ServerForm("", "", "")

    return ServerForm("" if unit.port is None else str(unit.port), unit.library_dir or "", unit.data_dir or "")


def _changed_limit(entered_mib: int, stored_bytes: int) -> int | None:
    """The form shows whole MiB, so an untouched field keeps a limit the API set in bytes."""
    return None if entered_mib == stored_bytes // MIB else entered_mib * MIB


def _server_settings(request: Request) -> ServerSettings:
    return request.app.state.server_settings


def _stored_limits_mib(request: Request) -> tuple[int, int]:
    settings = _server_settings(request).current()
    return settings.max_image_upload_bytes // MIB, settings.max_video_upload_bytes // MIB


def _stored_form(request: Request) -> SettingsForm:
    return SettingsForm(_server_settings(request).current().path_template, *_stored_limits_mib(request))


def _refused(
    request: Request, session: AdminSession, section: str, form: SettingsForm, problem: Problem
) -> HTMLResponse:
    return _page(request, session, section, form, error=problem_message(problem), status_code=problem.status)


def _page(
    request: Request,
    session: AdminSession,
    section: str,
    form: SettingsForm,
    error: str | None = None,
    saved: bool = False,
    relayout_job: int | None = None,
    server_form: ServerForm | None = None,
    sent: SentRequest | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings = _server_settings(request).current()
    server_management = _server_management(request).current()
    context = {
        "session": session,
        "sections": SECTIONS,
        "section": section,
        "form": form,
        "error": error,
        "saved": saved,
        "relayout_job": relayout_job,
        "library_dir": settings.library_dir,
        "image_upload_limit_mib": (IMAGE_UPLOAD_LIMIT_RANGE[0] // MIB, IMAGE_UPLOAD_LIMIT_RANGE[1] // MIB),
        "video_upload_limit_mib": (VIDEO_UPLOAD_LIMIT_RANGE[0] // MIB, VIDEO_UPLOAD_LIMIT_RANGE[1] // MIB),
        "plasma_accent_colors": PLASMA_ACCENT_COLORS,
        "is_custom_accent": settings.web_accent_color not in dict(PLASMA_ACCENT_COLORS).values(),
        "update_check": request.app.state.updates.enabled(),
        "last_update_check": request.app.state.updates.last_check(),
        "server_version": request.app.state.updates.current_version,
        "server": server_management,
        "server_form": server_form or _stored_server_form(server_management),
        "sent": sent,
    }
    return templates.TemplateResponse(request, "settings.html", context, status_code=status_code)
