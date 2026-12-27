# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Tagging, only in the auto-tagging edition: one category at a time, chosen from a list (`?category=`), with its mode,
picture model and terms and what the tagger did there. The parts the tagger changes are also served alone (/progress),
for the page's script to keep them up to date; Settings → Tagging uses them too, for This computer."""

from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from photobook_db.admin_web._messages import problem_message
from photobook_db.admin_web._session import AdminForm, AdminPage, AdminSession, PageError
from photobook_db.admin_web._tagging import (
    LABELS,
    AutomaticTagsAnswer,
    field_message,
    is_not_possible,
    live_context,
    restore_page,
    tagger,
    tagging_settings,
    turning_off_page,
)
from photobook_db.admin_web._templates import templates
from photobook_db.admin_web.namespaces import tags_path
from photobook_db.services.auto_tagging import AUTO_TAG_MODES, DEFAULT_NEVER, CategorySettings, CategoryState
from photobook_db.services.tags import CATEGORY_NAMESPACE, TagName
from photobook_db.utils.problems import Problem

router = APIRouter(prefix="/tagging")

PAGE_PATH = "/admin/tagging"
# Learning shows what the tagger would add and adds nothing; tagging adds, and keeps learning
MODE_NAMES = {"off": "Off", "learning": "Preview", "tagging": "On"}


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
    additions: int | None  # as CategoryBlock.additions; None: not ready, and none
    state: str


@dataclass(frozen=True)
class CategoryBlock:
    """The category shown: its settings, the form (what is stored, or what was entered and refused), and what the
    tagger did there."""

    settings: CategorySettings
    form: CategoryForm
    state: CategoryState
    additions: dict[str, int]  # by tag: items the tagger would add it to; when on, those that have it from the tagger

    @property
    def ready_tags(self) -> int:
        return sum(result.ready for result in self.state.tags.values())

    @property
    def all_additions(self) -> int:
        return sum(self.additions.values())

    @property
    def tag_rows(self) -> list[TagRow]:
        """Ready ones first, then those not accurate enough, then those with too few examples, the closest first."""
        learned = sorted(self.state.tags.items(), key=lambda item: (not item[1].ready, -item[1].examples, item[0]))
        rows = [
            TagRow(
                tag,
                result.examples,
                result.accuracy,
                self.additions.get(tag, 0 if result.ready else None),
                "Ready" if result.ready else "Not accurate enough",
            )
            for tag, result in learned
        ]
        too_few = sorted(self.state.too_few.items(), key=lambda item: (item[1].missing, item[0]))
        rows += [
            TagRow(
                tag,
                few.examples,
                None,
                self.additions.get(tag),
                f"{few.missing} more example{'' if few.missing == 1 else 's'}",
            )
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
    tag = _category(request, category)
    defaults = [(LABELS["model"], "Automatic", False), (LABELS["skip"], "nothing", False)]
    defaults.append((LABELS["never"], " ".join(DEFAULT_NEVER), True))
    return restore_page(
        request,
        session,
        f"Restore Defaults of {tag.name}",
        f"Restore the defaults of {tag.name}?",
        defaults,
        "Its mode and the automatic tags stay.",
        action="/admin/tagging/restore",
        back=(category_path(category), tag.name),
        fields={"category": tag.name},
    )


@router.post("/restore")
def restore_category(request: Request, _session: AdminForm, category: Annotated[str, Form()]) -> RedirectResponse:
    """Its mode stays."""
    tagging_settings(request).restore_category_defaults(_category(request, category))
    return RedirectResponse(f"{category_path(category)}&saved=true", status_code=303)


def category_path(category: str) -> str:
    return f"{PAGE_PATH}?{urlencode({'category': category})}"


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
    state = tagger(request).state(category)
    # A learning leaves out the items that have the tag already: it does not tell how many the tagger added it to
    additions = tagger(request).automatic_tag_counts(category) if settings.mode == "tagging" else state.additions
    return CategoryBlock(settings, typed or stored, state, additions)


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
