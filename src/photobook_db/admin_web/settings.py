# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The server's settings, a section at a time (`?section=`), each with a form of its own; Server is Server
Management, carried out by the host helper. Tagging is only in the auto-tagging edition."""

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web._theme import PLASMA_ACCENT_COLORS
from photobook_db.admin_web._tagging import (
    LABELS,
    MODEL_KINDS,
    AutomaticTagsAnswer,
    field_message,
    is_not_possible,
    live_context,
    restore_page,
    tagger,
    tagging_settings,
    turning_off_page,
)
from photobook_db.services.auto_tagging import (
    DEFAULT_NUMBERS,
    MIN_ACCURACY_LIMITS,
    MIN_EXAMPLES_LIMITS,
    PICTURE_MODELS,
    ModelNumbers,
)
from photobook_db.services.importer import IMAGE_UPLOAD_LIMIT_RANGE, VIDEO_UPLOAD_LIMIT_RANGE
from photobook_db.services.media import DELETIONS_KEPT_DAYS_RANGE, DeletionsService
from photobook_db.services.server_management import ManagementState, RequestKind, ServerManagement
from photobook_db.services.server_settings import ServerSettings, ServerSettingsInfo, SettingsChanges
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/settings")

MIB = 1024 * 1024
# The sidebar's order
SECTIONS = {
    "general": "General",
    "uploads": "Uploads",
    "library": "Library",
    "tagging": "Tagging",
    "updates": "Updates",
    "server": "Server",
}


@dataclass(frozen=True)
class SettingsForm:
    """What the forms show: the stored settings, or what was entered and refused."""

    path_template: str
    max_image_upload_mib: int
    max_video_upload_mib: int


@dataclass(frozen=True)
class ServerForm:
    """The Server section's fields: what the host helper reports, or what was entered and refused. Named like the
    requests that change them (RequestKind)."""

    port: str
    library_dir: str
    data_dir: str


@dataclass(frozen=True)
class TaggingForm:
    """The tagger's cores and each picture model's numbers: what is stored, or what was entered and refused."""

    cores: int
    numbers: dict[str, ModelNumbers]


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
    if section not in _sections(request):
        raise PageError(404, "There are no such settings.")

    return _page(request, session, section, saved=saved, relayout_job=relayout_job)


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
        return _refused(request, session, "general", problem)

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
        return _refused(request, session, "uploads", problem, form)

    return RedirectResponse("/admin/settings?section=uploads&saved=true", status_code=303)


@router.post("/library", response_class=HTMLResponse)
def save_path_template(request: Request, session: AdminForm, path_template: Annotated[str, Form()]) -> Response:
    server_settings = _server_settings(request)
    try:
        _settings, relayout_job = server_settings.change(SettingsChanges(path_template=path_template), session.user.id)
    except Problem as problem:
        form = replace(_stored_form(server_settings.current()), path_template=path_template)
        return _refused(request, session, "library", problem, form)

    target = "/admin/settings?section=library&saved=true"
    if relayout_job is not None:
        target += f"&relayout_job={relayout_job.id}"

    return RedirectResponse(target, status_code=303)


@router.post("/recovery", response_class=HTMLResponse)
def save_days_in_recovery(
    request: Request,
    session: AdminForm,
    days_in_recovery: Annotated[int, Form()],
    confirmed: Annotated[bool, Form()] = False,
) -> Response:
    """Asks first if fewer days would delete something for good right away."""
    deletions: DeletionsService = request.app.state.deletions
    try:
        ended = 0 if confirmed else deletions.media_ended_by(days_in_recovery)
        if ended:
            context = {"session": session, "days": days_in_recovery, "count": ended}
            return templates.TemplateResponse(request, "recovery_days.html", context)

        deletions.set_deletions_kept_days(days_in_recovery)
    except Problem as problem:
        return _page(
            request, session, "library", error=problem_message(problem), days_in_recovery=days_in_recovery,
            status_code=problem.status,
        )

    return RedirectResponse("/admin/settings?section=library&saved=true", status_code=303)


@router.post("/updates")
def save_update_check(
    request: Request, _session: AdminForm, update_check: Annotated[bool, Form()] = False
) -> RedirectResponse:
    request.app.state.updates.set_enabled(update_check)
    return RedirectResponse("/admin/settings?section=updates&saved=true", status_code=303)


@router.post("/updates/check")
def check_for_updates(request: Request, _session: AdminForm) -> RedirectResponse:
    """Waits for GitHub's answer, or until it counts as a failure; the page then shows either."""
    request.app.state.updates.check_now()
    return RedirectResponse("/admin/settings?section=updates#last-update-check", status_code=303)


@router.post("/updates/update", response_class=HTMLResponse)
def update_server(
    request: Request,
    session: AdminForm,
    password: Annotated[str, Form()],
    new_line_confirmed: Annotated[bool, Form()] = False,
) -> HTMLResponse:
    newer = request.app.state.updates.newer_release()
    try:
        request.app.state.auth.confirm_password(session.user.id, password)
        _server_management(request).request_update(newer, new_line_confirmed)
    except Problem as problem:
        return _refused(request, session, "updates", problem)

    assert newer is not None  # request_update() refuses None
    sent = SentRequest(RequestKind.UPDATE, newer.version, None, None)
    return _page(request, session, "updates", sent=sent)


@router.post("/tagging/switch", response_class=HTMLResponse)
def turn_tagging(
    request: Request,
    session: AdminForm,
    on: Annotated[bool, Form()],
    automatic_tags: Annotated[AutomaticTagsAnswer, Form()] = "",
) -> Response:
    """Turning it off asks first whether to remove every automatic tag, if there are any."""
    settings = tagging_settings(request)
    turning_off = not on and settings.is_on()
    count = tagger(request).items_with_automatic_tags() if turning_off and not automatic_tags else 0
    if count:
        return turning_off_page(
            request,
            session,
            "Turn auto tagging off?",
            count,
            action="/admin/settings/tagging/switch",
            fields={"on": "false"},
            texts={},
            cancel_path="/admin/settings?section=tagging",
        )

    try:
        settings.turn(on)
    except Problem as problem:
        return _refused(request, session, "tagging", problem)

    if turning_off and automatic_tags == "remove":
        tagger(request).remove_automatic_tags()
    return RedirectResponse("/admin/settings?section=tagging&saved=true", status_code=303)


@router.post("/tagging/numbers", response_class=HTMLResponse)
def save_tagging_numbers(
    request: Request,
    session: AdminForm,
    cores: Annotated[int, Form()],
    drawings_min_examples: Annotated[int, Form()],
    drawings_min_accuracy: Annotated[int, Form()],
    photos_min_examples: Annotated[int, Form()],
    photos_min_accuracy: Annotated[int, Form()],
) -> Response:
    numbers = {
        "drawings": ModelNumbers(drawings_min_examples, drawings_min_accuracy),
        "photos": ModelNumbers(photos_min_examples, photos_min_accuracy),
    }
    try:
        tagging_settings(request).change_numbers_and_cores(numbers, cores)
    except Problem as problem:
        return _page(
            request, session, "tagging", error=field_message(problem), tagging_form=TaggingForm(cores, numbers),
            status_code=problem.status,
        )

    return RedirectResponse("/admin/settings?section=tagging&saved=true", status_code=303)


@router.get("/tagging/restore", response_class=HTMLResponse)
def restore_tagging_defaults_page(request: Request, session: AdminPage) -> HTMLResponse:
    tagging_settings(request)
    defaults = [(LABELS["cores"], "1", False)]
    for model, numbers in DEFAULT_NUMBERS.items():
        shown = f"{numbers.min_examples} human examples, right at least {numbers.min_accuracy}%"
        defaults.append((MODEL_KINDS[model], shown, False))
    return restore_page(
        request,
        session,
        "Restore Defaults",
        "Restore the tagging defaults?",
        defaults,
        "The main switch and every category's settings stay.",
        action="/admin/settings/tagging/restore",
        back=("/admin/settings?section=tagging", "the settings"),
    )


@router.post("/tagging/restore")
def restore_tagging_defaults(request: Request, _session: AdminForm) -> RedirectResponse:
    """The cores and the numbers; the main switch and the categories' settings stay."""
    tagging_settings(request).restore_defaults()
    return RedirectResponse("/admin/settings?section=tagging&saved=true", status_code=303)


@router.post("/server/port", response_class=HTMLResponse)
def change_port(
    request: Request, session: AdminForm, port: Annotated[int, Form()], password: Annotated[str, Form()]
) -> HTMLResponse:
    return _send_to_helper(
        request, session, password, RequestKind.PORT, str(port), lambda helper: helper.request_port(port)
    )


@router.post("/server/library", response_class=HTMLResponse)
def move_library(
    request: Request, session: AdminForm, folder: Annotated[str, Form()], password: Annotated[str, Form()]
) -> HTMLResponse:
    return _move_folder(request, session, password, RequestKind.LIBRARY_DIR, folder)


@router.post("/server/database", response_class=HTMLResponse)
def move_database(
    request: Request, session: AdminForm, folder: Annotated[str, Form()], password: Annotated[str, Form()]
) -> HTMLResponse:
    return _move_folder(request, session, password, RequestKind.DATA_DIR, folder)


def _move_folder(
    request: Request, session: AdminSession, password: str, kind: RequestKind, folder: str
) -> HTMLResponse:
    return _send_to_helper(
        request, session, password, kind, folder, lambda helper: helper.request_folder(kind, folder)
    )


def _send_to_helper(
    request: Request,
    session: AdminSession,
    password: str,
    kind: RequestKind,
    entered: str,
    send: Callable[[ServerManagement], str],
) -> HTMLResponse:
    """Answered with the page itself, not a redirect: the server may restart before a browser could follow one."""
    management = _server_management(request)
    before = management.current()
    back_in = None
    try:
        request.app.state.auth.confirm_password(session.user.id, password)
        if kind != RequestKind.PORT:  # measured before it moves, and only for a request that is sent
            back_in = _rough_duration(management.move_estimate(kind))
        send(management)
    except Problem as problem:
        server_form = replace(_stored_server_form(before), **{kind.value: entered})
        return _page(
            request, session, "server", error=problem_message(problem), server_form=server_form,
            status_code=problem.status,
        )

    new_address = None
    browser_port = request.url.port or (443 if request.url.scheme == "https" else 80)
    if kind == RequestKind.PORT and browser_port == _unit_port(before):  # not through a proxy on another port
        new_address = str(request.url.replace(port=int(entered), path="/admin/settings", query="section=server"))
    sent = SentRequest(kind, entered.strip(), new_address, back_in)
    return _page(request, session, "server", sent=sent)


def _rough_duration(duration: timedelta) -> str:
    """Rounded up: whole minutes, above an hour 5 minutes at a time."""
    minutes = max(1, math.ceil(duration.total_seconds() / 60))
    if minutes < 60:
        return "1 minute" if minutes == 1 else f"{minutes} minutes"

    hours, rest = divmod(5 * math.ceil(minutes / 5), 60)
    text = "1 hour" if hours == 1 else f"{hours} hours"
    return text if rest == 0 else f"{text} {rest} minutes"


def _sections(request: Request) -> dict[str, str]:
    """Tagging only in the auto-tagging edition."""
    if request.app.state.auto_tagger is not None:
        return SECTIONS

    return {key: name for key, name in SECTIONS.items() if key != "tagging"}


def _tagging_context(request: Request, form: TaggingForm | None) -> dict[str, object]:
    settings = tagging_settings(request)
    stored = TaggingForm(settings.cores(), {model: settings.numbers(model) for model in PICTURE_MODELS})
    return live_context(request) | {
        "max_cores": settings.max_cores(),
        "tagging_form": form or stored,
        "min_examples_limits": MIN_EXAMPLES_LIMITS,
        "min_accuracy_limits": MIN_ACCURACY_LIMITS,
    }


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


def _stored_form(stored: ServerSettingsInfo) -> SettingsForm:
    return SettingsForm(
        stored.path_template, stored.max_image_upload_bytes // MIB, stored.max_video_upload_bytes // MIB
    )


def _refused(
    request: Request, session: AdminSession, section: str, problem: Problem, form: SettingsForm | None = None
) -> HTMLResponse:
    return _page(request, session, section, form, error=problem_message(problem), status_code=problem.status)


def _page(
    request: Request,
    session: AdminSession,
    section: str,
    form: SettingsForm | None = None,
    error: str | None = None,
    saved: bool = False,
    relayout_job: int | None = None,
    server_form: ServerForm | None = None,
    sent: SentRequest | None = None,
    tagging_form: TaggingForm | None = None,
    days_in_recovery: int | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Without a form or days given, those show what is stored."""
    settings = _server_settings(request).current()
    server_management = _server_management(request).current()
    context = {
        "session": session,
        "sections": _sections(request),
        "section": section,
        "form": form or _stored_form(settings),
        "error": error,
        "saved": saved,
        "relayout_job": relayout_job,
        "days_in_recovery": (
            request.app.state.deletions.deletions_kept_days() if days_in_recovery is None else days_in_recovery
        ),
        "days_in_recovery_range": DELETIONS_KEPT_DAYS_RANGE,
        "library_folder": _server_management(request).host_folders().library,
        "image_upload_limit_mib": (IMAGE_UPLOAD_LIMIT_RANGE[0] // MIB, IMAGE_UPLOAD_LIMIT_RANGE[1] // MIB),
        "video_upload_limit_mib": (VIDEO_UPLOAD_LIMIT_RANGE[0] // MIB, VIDEO_UPLOAD_LIMIT_RANGE[1] // MIB),
        "plasma_accent_colors": PLASMA_ACCENT_COLORS,
        "is_custom_accent": settings.web_accent_color not in dict(PLASMA_ACCENT_COLORS).values(),
        "update_check": request.app.state.updates.enabled(),
        "last_update_check": request.app.state.updates.last_check(),
        "newer_release": request.app.state.updates.newer_release(),
        "server_version": request.app.state.updates.current_version,
        "server": server_management,
        "server_form": server_form or _stored_server_form(server_management),
        "sent": sent,
    }
    if "tagging" in context["sections"]:  # the search of every section knows its settings
        context["not_possible"] = is_not_possible(tagging_settings(request).hardware())
    if section == "tagging":
        context |= _tagging_context(request, tagging_form)
    return templates.TemplateResponse(request, "settings.html", context, status_code=status_code)
