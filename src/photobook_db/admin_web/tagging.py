# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Tagging, only in the auto-tagging edition: one category at a time, chosen from a list (`?category=`), with its mode,
picture model and terms and what the tagger did there. The parts the tagger changes are also served alone (/progress),
for the page's script to keep them up to date; Settings → Tagging uses them too, for This computer."""

from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web.namespaces import tags_path
from photobook_db.services.auto_tagging import (
    AUTO_TAG_MODES,
    CATEGORY_NAMESPACE,
    DEFAULT_NEVER,
    AutoTagging,
    AutoTaggingSettings,
    CategorySettings,
    CategoryState,
    HardwareCheck,
    Suitability,
)
from photobook_db.services.tags import TagName
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/tagging")

PAGE_PATH = "/admin/tagging"
MODEL_KINDS = {"drawings": "Drawings", "photos": "Photos"}
MODEL_NAMES = {"drawings": "WD ViT Tagger v3", "photos": "DINOv2 small"}
# Learning shows what the tagger would add and adds nothing; tagging adds, and keeps learning
MODE_NAMES = {"off": "Off", "learning": "Preview", "tagging": "On"}
TERM_LISTS = {"skip": "Skip items with", "never": "Never add"}
_FIELD_LABELS = {
    "cores": "CPU cores",
    "min_examples": "Human examples",
    "min_accuracy": "Right at least",
    "mode": "Mode",
    "model": "Picture model",
}


@dataclass(frozen=True)
class CategoryForm:
    mode: str
    model: str  # empty: Automatic
    skip: str  # one term per line
    never: str


@dataclass(frozen=True)
class TagRow:
    tag: str
    examples: int  # by humans
    accuracy: float | None  # in its own test; None: not learned yet
    additions: int | None  # items it would add the tag to, or added it to; None: not ready
    state: str


# When turning off with automatic tags left: the answer to the question
AutomaticTagsAnswer = Literal["", "keep", "remove"]  # "": not asked yet


@dataclass(frozen=True)
class CategoryBlock:
    """The category shown: its settings, the form (what is stored, or what was entered and refused), and what the
    tagger did there."""

    settings: CategorySettings
    form: CategoryForm
    state: CategoryState

    @property
    def ready_tags(self) -> int:
        return sum(result.ready for result in self.state.tags.values())

    @property
    def additions(self) -> int:
        return sum(self.state.additions.values())

    @property
    def tag_rows(self) -> list[TagRow]:
        """Ready ones first, then those not accurate enough, then those with too few examples, the closest first."""
        learned = sorted(self.state.tags.items(), key=lambda item: (not item[1].ready, -item[1].examples, item[0]))
        rows = [
            TagRow(
                tag,
                result.examples,
                result.accuracy,
                self.state.additions.get(tag, 0) if result.ready else None,
                "Ready" if result.ready else "Not accurate enough",
            )
            for tag, result in learned
        ]
        too_few = sorted(self.state.too_few.items(), key=lambda item: (item[1].missing, item[0]))
        rows += [
            TagRow(tag, few.examples, None, None, f"{few.missing} more example{'' if few.missing == 1 else 's'}")
            for tag, few in too_few
        ]
        return rows


@router.get("", response_class=HTMLResponse)
def tagging_page(
    request: Request, session: AdminPage, category: str | None = None, saved: bool = False
) -> HTMLResponse:
    """Without a category: the first one."""
    return _page(request, session, category, saved=saved)


@router.get("/progress", response_class=HTMLResponse)
def progress(request: Request, _session: AdminPage, category: str | None = None) -> HTMLResponse:
    """This computer, and with a category that category's progress."""
    block = None if category is None else _block(request, _category(request, category))
    context = live_context(request) | {"block": block}
    return templates.TemplateResponse(request, "tagging_progress.html", context)


@router.post("", response_class=HTMLResponse)
def save_category(
    request: Request,
    session: AdminForm,
    category: Annotated[str, Form()],  # its name in the category namespace
    mode: Annotated[str, Form()],
    model: Annotated[str, Form()] = "",
    skip: Annotated[str, Form()] = "",
    never: Annotated[str, Form()] = "",
    automatic_tags: Annotated[AutomaticTagsAnswer, Form()] = "",
) -> Response:
    """Turning a category off asks first whether to remove its automatic tags, if it has any; after checking the rest,
    so that the answer is not asked for again."""
    tag = _category(request, category)
    settings = tagging_settings(request)
    skip_lines, never_lines = _terms(skip), _terms(never)
    skip_terms, never_terms = [term for _, term in skip_lines], [term for _, term in never_lines]

    def refused(problem: Problem) -> HTMLResponse:
        line_numbers = {"skip": [line for line, _ in skip_lines], "never": [line for line, _ in never_lines]}
        typed = CategoryForm(mode, model, skip, never)
        return _page(
            request, session, category, typed, field_message(problem, line_numbers), status_code=problem.status
        )

    try:
        settings.check_category(tag, mode, model or None, skip_terms, never_terms)
    except Problem as problem:
        return refused(problem)

    turning_off = mode == "off" and settings.category(tag).mode != "off"
    count = tagger(request).items_with_automatic_tags(tag) if turning_off and not automatic_tags else 0
    if count:
        return turning_off_page(
            request,
            session,
            f"Turn {category} off?",
            count,
            action=PAGE_PATH,
            fields={"category": category, "mode": mode, "model": model},
            texts={"skip": skip, "never": never},
            cancel_path=category_path(category),
        )

    try:
        settings.change_category(tag, mode, model or None, skip_terms, never_terms)
    except Problem as problem:  # e.g. the category deleted meanwhile
        return refused(problem)

    if turning_off and automatic_tags == "remove":
        tagger(request).remove_automatic_tags(tag)
    return RedirectResponse(f"{category_path(category)}&saved=true", status_code=303)


@router.get("/restore", response_class=HTMLResponse)
def restore_category_page(request: Request, session: AdminPage, category: str) -> HTMLResponse:
    """Asks first."""
    tag = _category(request, category)
    context = {
        "session": session,
        "category": tag,
        "default_never": DEFAULT_NEVER,
        "back_path": category_path(category),
    }
    return templates.TemplateResponse(request, "tagging_restore.html", context)


@router.post("/restore")
def restore_category(request: Request, _session: AdminForm, category: Annotated[str, Form()]) -> RedirectResponse:
    """Its mode stays."""
    tagging_settings(request).restore_category_defaults(_category(request, category))
    return RedirectResponse(f"{category_path(category)}&saved=true", status_code=303)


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


def category_path(category: str) -> str:
    return f"{PAGE_PATH}?{urlencode({'category': category})}"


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
    if first in TERM_LISTS:
        return f"{TERM_LISTS[first]}, line {term_lines[first][int(rest)]}" if rest else TERM_LISTS[first]
    if first in MODEL_KINDS and rest:
        return f"{MODEL_KINDS[first]}, {_FIELD_LABELS[rest]}"

    return _FIELD_LABELS.get(field, field)


def _terms(text: str) -> list[tuple[int, str]]:
    """Each term with its line, counted from 1; empty lines are left out but counted."""
    return [(number, line.strip()) for number, line in enumerate(text.splitlines(), start=1) if line.strip()]


def _category(request: Request, name: str) -> TagName:
    """Raises a 404 page for a name that is no category (any more)."""
    tag = TagName(CATEGORY_NAMESPACE, name)
    try:
        tagging_settings(request).category(tag)
    except Problem as problem:
        raise PageError(problem.status, problem_message(problem)) from None

    return tag


def _block(request: Request, category: TagName, typed: CategoryForm | None = None) -> CategoryBlock:
    settings = tagging_settings(request).category(category)
    stored = CategoryForm(settings.mode, settings.model or "", "\n".join(settings.skip), "\n".join(settings.never))
    return CategoryBlock(settings, typed or stored, tagger(request).state(category))


def _page(
    request: Request,
    session: AdminSession,
    category: str | None,
    typed: CategoryForm | None = None,
    error: str | None = None,
    saved: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    settings = tagging_settings(request)
    names = [one.category.name for one in settings.categories()]
    shown = category if category is not None else (names[0] if names else None)
    context = live_context(request) | {
        "session": session,
        "not_possible": is_not_possible(settings.hardware()),
        "category_names": names,
        "block": None if shown is None else _block(request, _category(request, shown), typed),
        "error": error,
        "saved": saved,
        "mode_names": {mode: MODE_NAMES[mode] for mode in AUTO_TAG_MODES},
        "categories_path": tags_path(CATEGORY_NAMESPACE),
    }
    return templates.TemplateResponse(request, "tagging.html", context, status_code=status_code)
