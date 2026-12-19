# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Auto Tagging, only in the auto-tagging edition: the main switch, the tagger's cores and each picture model's
numbers, and every category's mode, picture model and terms with what the tagger did there. The parts the tagger
changes are also served alone (/progress), for the page's script to keep them up to date."""

from dataclasses import dataclass
from typing import Annotated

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
    DEFAULT_NUMBERS,
    MIN_ACCURACY_LIMITS,
    MIN_EXAMPLES_LIMITS,
    PICTURE_MODELS,
    AutoTagging,
    AutoTaggingSettings,
    CategorySettings,
    CategoryState,
    ModelNumbers,
    Suitability,
)
from photobook_db.services.tags import TagName
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/auto-tagging")

PAGE_PATH = "/admin/auto-tagging"
MODEL_KINDS = {"drawings": "Drawings", "photos": "Photos"}
MODEL_NAMES = {"drawings": "WD ViT Tagger v3", "photos": "DINOv2 small"}
MODE_NAMES = {"off": "Off", "learning": "Learning", "tagging": "Tagging"}
TERM_LISTS = {"skip": "Skip items with", "never": "Never add"}
_FIELD_LABELS = {
    "cores": "CPU cores",
    "min_examples": "Human examples",
    "min_accuracy": "Right at least",
    "mode": "Mode",
    "model": "Picture model",
}


@dataclass(frozen=True)
class NumbersForm:
    """The cores and each model's numbers: what is stored, or what was entered and refused."""

    cores: int
    numbers: dict[str, ModelNumbers]


@dataclass(frozen=True)
class CategoryForm:
    mode: str
    model: str  # empty: Automatic
    skip: str  # one term per line
    never: str


@dataclass(frozen=True)
class Notice:
    """Shown at one of the page's forms: "switch", "numbers" or a category tag (category:x)."""

    form: str
    error: str | None = None  # None: saved


@dataclass(frozen=True)
class CategoryBlock:
    settings: CategorySettings
    form: CategoryForm
    state: CategoryState

    @property
    def ready_tags(self) -> int:
        return sum(result.ready for result in self.state.tags.values())

    @property
    def additions(self) -> int:
        return sum(self.state.additions.values())


@router.get("", response_class=HTMLResponse)
def auto_tagging_page(request: Request, session: AdminPage, saved: str | None = None) -> HTMLResponse:
    return _page(request, session, None if saved is None else Notice(saved))


@router.get("/progress", response_class=HTMLResponse)
def progress(request: Request, _session: AdminPage) -> HTMLResponse:
    context = _live_context(request) | {"blocks": _blocks(request)}
    return templates.TemplateResponse(request, "auto_tagging_progress.html", context)


@router.post("/switch", response_class=HTMLResponse)
def turn(request: Request, session: AdminForm, on: Annotated[bool, Form()]) -> Response:
    """Off keeps the automatic tags."""
    try:
        _settings(request).turn(on)
    except Problem as problem:
        return _page(request, session, Notice("switch", _message(problem)), status_code=problem.status)

    return _saved("switch")


@router.post("/numbers", response_class=HTMLResponse)
def save_numbers(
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
        _settings(request).change_numbers_and_cores(numbers, cores)
    except Problem as problem:
        notice = Notice("numbers", _message(problem))
        return _page(request, session, notice, NumbersForm(cores, numbers), status_code=problem.status)

    return _saved("numbers")


@router.get("/restore", response_class=HTMLResponse)
def restore_defaults_page(request: Request, session: AdminPage) -> HTMLResponse:
    """Asks first."""
    _tagger(request)
    context = {
        "session": session,
        "default_numbers": DEFAULT_NUMBERS,
        "default_never": DEFAULT_NEVER,
        "model_kinds": MODEL_KINDS,
        "page_path": PAGE_PATH,
    }
    return templates.TemplateResponse(request, "auto_tagging_restore.html", context)


@router.post("/restore")
def restore_defaults(request: Request, _session: AdminForm) -> RedirectResponse:
    """The switch, the modes and the automatic tags stay."""
    _settings(request).restore_defaults()
    return _saved("numbers")


@router.post("/category", response_class=HTMLResponse)
def save_category(
    request: Request,
    session: AdminForm,
    category: Annotated[str, Form()],  # its name in the category namespace
    mode: Annotated[str, Form()],
    model: Annotated[str, Form()] = "",
    skip: Annotated[str, Form()] = "",
    never: Annotated[str, Form()] = "",
) -> Response:
    tag = TagName(CATEGORY_NAMESPACE, category)
    skip_lines, never_lines = _terms(skip), _terms(never)
    try:
        _settings(request).change_category(
            tag, mode, model or None, [term for _, term in skip_lines], [term for _, term in never_lines]
        )
    except Problem as problem:
        if problem.status == 404:  # no such category (any more)
            raise PageError(404, problem_message(problem)) from None

        line_numbers = {"skip": [line for line, _ in skip_lines], "never": [line for line, _ in never_lines]}
        notice = Notice(str(tag), _message(problem, line_numbers))
        typed = (tag, CategoryForm(mode, model, skip, never))
        return _page(request, session, notice, typed=typed, status_code=problem.status)

    return _saved(str(tag))


def _terms(text: str) -> list[tuple[int, str]]:
    """Each term with its line, counted from 1; empty lines are left out but counted."""
    return [(number, line.strip()) for number, line in enumerate(text.splitlines(), start=1) if line.strip()]


def _message(problem: Problem, term_lines: dict[str, list[int]] | None = None) -> str:
    """Names the field as the page does, and a term by its line."""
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


def _saved(form: str) -> RedirectResponse:
    anchor = form if form in ("switch", "numbers") else f"category-{form.partition(':')[2]}"
    return RedirectResponse(f"{PAGE_PATH}?saved={form}#{anchor}", status_code=303)


def _tagger(request: Request) -> AutoTagging:
    """The page exists only in the auto-tagging edition."""
    tagger: AutoTagging | None = request.app.state.auto_tagger
    if tagger is None:
        raise PageError(404, "This edition of photobook-db has no auto tagging.")

    return tagger


def _settings(request: Request) -> AutoTaggingSettings:
    _tagger(request)
    return request.app.state.auto_tagging


def _stored_form(settings: CategorySettings) -> CategoryForm:
    return CategoryForm(settings.mode, settings.model or "", "\n".join(settings.skip), "\n".join(settings.never))


def _blocks(request: Request, typed: tuple[TagName, CategoryForm] | None = None) -> list[CategoryBlock]:
    tagger = _tagger(request)
    return [
        CategoryBlock(
            settings,
            typed[1] if typed is not None and typed[0] == settings.category else _stored_form(settings),
            tagger.state(settings.category),
        )
        for settings in _settings(request).categories()
    ]


def _live_context(request: Request) -> dict[str, object]:
    """What the parts the tagger changes need, on the page and alone."""
    settings = _settings(request)
    return {
        "hardware": settings.hardware(),
        "is_on": settings.is_on(),
        "model_kinds": MODEL_KINDS,
        "model_names": MODEL_NAMES,
    }


def _page(
    request: Request,
    session: AdminSession,
    notice: Notice | None = None,
    numbers_form: NumbersForm | None = None,
    typed: tuple[TagName, CategoryForm] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Without a form given, those show what is stored."""
    settings = _settings(request)
    hardware = settings.hardware()
    stored_numbers = NumbersForm(settings.cores(), {model: settings.numbers(model) for model in PICTURE_MODELS})
    context = _live_context(request) | {
        "session": session,
        "not_possible": hardware is not None and hardware.suitability == Suitability.NOT_POSSIBLE,
        "max_cores": settings.max_cores(),
        "numbers_form": numbers_form or stored_numbers,
        "blocks": _blocks(request, typed),
        "notice": notice,
        "mode_names": {mode: MODE_NAMES[mode] for mode in AUTO_TAG_MODES},
        "min_examples_limits": MIN_EXAMPLES_LIMITS,
        "min_accuracy_limits": MIN_ACCURACY_LIMITS,
        "categories_path": tags_path(CATEGORY_NAMESPACE),
    }
    return templates.TemplateResponse(request, "auto_tagging.html", context, status_code=status_code)
