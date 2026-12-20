# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What the Tagging page and Settings → Tagging share: the tagger of the auto-tagging edition, the parts the tagger
changes, the names of the fields, and the question before turning auto tagging or a category off."""

from typing import Literal

from fastapi import Request
from fastapi.responses import HTMLResponse

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.services.auto_tagging import AutoTagging, AutoTaggingSettings, HardwareCheck, Suitability
from photobook_db.utils.problems import Problem

MODEL_KINDS = {"drawings": "Drawings", "photos": "Photos"}
MODEL_NAMES = {"drawings": "WD ViT Tagger v3", "photos": "DINOv2 small"}
# The fields as the pages name them, also in their messages; the templates have them as tagging_labels
LABELS = {
    "mode": "Mode",
    "model": "Picture model",
    "skip": "Skip items with",
    "never": "Never add",
    "cores": "CPU cores",
    "min_examples": "Human examples",
    "min_accuracy": "Right at least",
}
templates.env.globals["tagging_labels"] = LABELS
_TERM_LISTS = ("skip", "never")

# When turning off with automatic tags left: the answer to the question
AutomaticTagsAnswer = Literal["", "keep", "remove"]  # "": not asked yet


def turning_off_page(
    request: Request,
    session: AdminSession,
    heading: str,
    count: int,
    action: str,
    fields: dict[str, str],
    texts: dict[str, str],
    cancel_path: str,
) -> HTMLResponse:
    """Asks whether to keep or remove the automatic tags of so many items, and sends the form again with the answer.
    texts: fields of several lines."""
    context = {
        "session": session,
        "heading": heading,
        "count": count,
        "action": action,
        "fields": fields,
        "texts": texts,
        "cancel_path": cancel_path,
    }
    return templates.TemplateResponse(request, "tagging_off.html", context)


def restore_page(
    request: Request,
    session: AdminSession,
    title: str,
    heading: str,
    defaults: list[tuple[str, str, bool]],
    staying: str,
    action: str,
    back: tuple[str, str],
    fields: dict[str, str] | None = None,
) -> HTMLResponse:
    """Asks before restoring defaults. defaults: label, value, and whether the value is code. back: the path and the
    name of the page it came from."""
    back_path, back_name = back
    context = {
        "session": session,
        "title": title,
        "heading": heading,
        "defaults": defaults,
        "staying": staying,
        "action": action,
        "fields": fields or {},
        "back_path": back_path,
        "back_label": f"Back to {back_name}",
    }
    return templates.TemplateResponse(request, "tagging_restore.html", context)


def tagger(request: Request) -> AutoTagging:
    """Tagging exists only in the auto-tagging edition."""
    found: AutoTagging | None = request.app.state.auto_tagger
    if found is None:
        raise PageError(404, "This edition of photobook-db has no auto tagging.")

    return found


def tagging_settings(request: Request) -> AutoTaggingSettings:
    tagger(request)
    return request.app.state.auto_tagging


def is_not_possible(hardware: HardwareCheck | None) -> bool:
    return hardware is not None and hardware.suitability == Suitability.NOT_POSSIBLE


def live_context(request: Request) -> dict[str, object]:
    """What the parts the tagger changes need, on the pages and alone."""
    settings = tagging_settings(request)
    return {
        "hardware": settings.hardware(),
        "is_on": settings.is_on(),
        "model_kinds": MODEL_KINDS,
        "model_names": MODEL_NAMES,
    }


def field_message(problem: Problem, term_lines: dict[str, list[int]] | None = None) -> str:
    """Names the field as the pages do, and a term by its line."""
    errors = problem.extra.get("errors", []) if problem.code == "validation_error" else []
    if not errors:
        return problem_message(problem)

    return " ".join(
        f"{_field_label(error['field'], term_lines or {})}: {error['message'].rstrip('.')}." for error in errors
    )


def _field_label(field: str, term_lines: dict[str, list[int]]) -> str:
    first, _, rest = field.partition(".")
    if first in _TERM_LISTS:
        return f"{LABELS[first]}, line {term_lines[first][int(rest)]}" if rest else LABELS[first]
    if first in MODEL_KINDS and rest:
        return f"{MODEL_KINDS[first]}, {LABELS[rest]}"

    return LABELS.get(field, field)
