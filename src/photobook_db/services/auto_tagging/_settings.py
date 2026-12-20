# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What the admin decides about auto tagging: a main switch, the two numbers of each picture model, and for each
category its mode, its picture model, and the terms for the items it skips and the tags it never adds."""

import os
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from photobook_db.db import Database, SettingsStore
from photobook_db.db.models import AUTO_TAG_MODES, PICTURE_MODELS, AutoTagCategory, AutoTagTerm, Namespace, Tag
from photobook_db.services.access import AccessService
from photobook_db.services.auto_tagging._availability import HardwareCheck, Suitability
from photobook_db.services.media import CategoryRules
from photobook_db.services.tags import CATEGORY_NAMESPACE, TagName, TagsService
from photobook_db.utils.problems import Problem, validation_error

SWITCH_SETTING = "auto_tagging"  # on unless an admin turns it off; the categories are off at first
NUMBERS_SETTING = "auto_tagging_numbers"
CORES_SETTING = "auto_tagging_cores"  # for the tagger process: one unless the admin gives it more
MIN_EXAMPLES_LIMITS = (20, 10_000)  # below 20 the test has too few items in each part to mean anything
MIN_ACCURACY_LIMITS = (50, 99)  # percent
DEFAULT_NEVER = ["rating:*"]


@dataclass(frozen=True)
class ModelNumbers:
    min_examples: int  # human examples a tag needs in a category
    min_accuracy: int  # percent of the tags its own test adds that must be right


DEFAULT_NUMBERS = {"drawings": ModelNumbers(60, 90), "photos": ModelNumbers(100, 90)}


@dataclass(frozen=True)
class CategorySettings:
    category: TagName
    mode: str  # one of AUTO_TAG_MODES
    model: str | None  # one of PICTURE_MODELS; None: the server compares both
    skip: list[str]  # items with a matching tag are not tagged
    never: list[str]  # matching tags are never added


class AutoTaggingSettings:
    def __init__(
        self,
        database: Database,
        settings: SettingsStore,
        tags: TagsService,
        access: AccessService,
        hardware: Callable[[], HardwareCheck | None] = lambda: None,
    ) -> None:
        """hardware: this start's check of the computer, None while it runs."""
        self._database = database
        self._settings = settings
        self._tags = tags
        self._access = access
        self._hardware = hardware
        self._listeners: list[Callable[[], None]] = []
        self._gone_listeners: list[Callable[[TagName], None]] = []

    def add_listener(self, listener: Callable[[], None]) -> None:
        """Called after any change; it must return at once."""
        self._listeners.append(listener)

    def add_gone_listener(self, listener: Callable[[TagName], None]) -> None:
        """Called with each category renamed, merged or deleted, once its tag is gone; it must return at once."""
        self._gone_listeners.append(listener)

    def category_gone(self, category: TagName) -> None:
        """For the tag admin, after the category's tag went."""
        for listener in self._gone_listeners:
            listener(category)

    def _changed(self) -> None:
        for listener in self._listeners:
            listener()

    def hardware(self) -> HardwareCheck | None:
        """This start's check of the computer; None while it runs, and in the standard edition."""
        return self._hardware()

    def is_on(self) -> bool:
        return self._settings.get(SWITCH_SETTING) is not False

    def turn(self, on: bool) -> None:
        """Raises 409 auto_tagging_not_possible for on, if this computer cannot run the tagger."""
        if on:
            self._check_possible()

        self._settings.set(SWITCH_SETTING, on)
        self._changed()

    def numbers(self, model: str) -> ModelNumbers:
        stored = (self._settings.get(NUMBERS_SETTING) or {}).get(model)
        return DEFAULT_NUMBERS[model] if stored is None else ModelNumbers(*stored)

    def cores(self) -> int:
        """Never more than the computer has now: it may have fewer than when the admin chose."""
        return min(self._settings.get(CORES_SETTING) or 1, self.max_cores())

    def max_cores(self) -> int:
        """Half of the cores the server may use: with all of them, searches were 58% slower (step B2)."""
        hardware = self._hardware()
        cores = hardware.machine.cores if hardware is not None else len(os.sched_getaffinity(0))
        return max(1, cores // 2)

    def change_cores(self, cores: int) -> None:
        """Raises 422 validation_error for fewer than one or more than max_cores()."""
        _check_within("cores", cores, (1, self.max_cores()))
        self._settings.set(CORES_SETTING, cores)
        self._changed()

    def lowest_min_examples(self) -> int:
        """For a category under Automatic before its first comparison: the examples that make the comparison due."""
        return min(self.numbers(model).min_examples for model in PICTURE_MODELS)

    def change_numbers(self, model: str, min_examples: int, min_accuracy: int) -> None:
        """Raises 422 validation_error for an unknown model or a number out of its limits."""
        _check_numbers(model, ModelNumbers(min_examples, min_accuracy))
        self._store_numbers({model: ModelNumbers(min_examples, min_accuracy)})
        self._changed()

    def change_numbers_and_cores(self, numbers: dict[str, ModelNumbers], cores: int) -> None:
        """All of them or none, as the web admin's form saves them. Raises 422 validation_error naming the first field
        out of its limits: `cores`, or a model's, e.g. `drawings.min_examples`."""
        _check_within("cores", cores, (1, self.max_cores()))
        for model, model_numbers in numbers.items():
            _check_numbers(model, model_numbers, field_prefix=f"{model}.")

        self._store_numbers(numbers)
        self._settings.set(CORES_SETTING, cores)
        self._changed()

    def _store_numbers(self, numbers: dict[str, ModelNumbers]) -> None:
        stored = dict(self._settings.get(NUMBERS_SETTING) or {})
        stored.update({model: [one.min_examples, one.min_accuracy] for model, one in numbers.items()})
        self._settings.set(NUMBERS_SETTING, stored)

    def categories(self) -> list[CategorySettings]:
        """One for every value of the category namespace, in their order."""
        return [self._category_settings(TagName(CATEGORY_NAMESPACE, name)) for name in self._category_names()]

    def category(self, category: TagName) -> CategorySettings:
        """Raises 404 not_found for a tag that is no category."""
        self._check_category(category)
        return self._category_settings(category)

    def change_category(
        self, category: TagName, mode: str, model: str | None, skip: list[str], never: list[str]
    ) -> CategorySettings:
        """Raises as check_category() does."""
        terms = self._checked_terms(category, mode, model, skip, never)
        with self._database.session() as session:
            category_id = _tag_id(session, category)
            session.merge(AutoTagCategory(category_tag_id=category_id, mode=mode, model=model))
            _replace_terms(session, category_id, terms)
            session.commit()

        self._changed()
        return self._category_settings(category)

    def check_category(
        self, category: TagName, mode: str, model: str | None, skip: list[str], never: list[str]
    ) -> None:
        """Whether change_category() would take these, without changing anything. Raises 404 not_found for a tag that is
        no category, 422 validation_error naming the field (and the line of a term, which is checked as a restricted tag
        is), or 409 auto_tagging_not_possible for a mode other than off."""
        self._checked_terms(category, mode, model, skip, never)

    def _checked_terms(
        self, category: TagName, mode: str, model: str | None, skip: list[str], never: list[str]
    ) -> dict[str, list[str]]:
        """By kind, as they are saved."""
        self._check_category(category)
        if mode not in AUTO_TAG_MODES:
            raise validation_error("mode", f"One of {', '.join(AUTO_TAG_MODES)}")
        if mode != "off":
            self._check_possible()
        if model is not None and model not in PICTURE_MODELS:
            raise validation_error("model", f"One of {', '.join(PICTURE_MODELS)}, or none for automatic")

        return {
            "skip": self._access.checked_restricted_tags(skip, "skip"),
            "never": self._access.checked_restricted_tags(never, "never"),
        }

    def tagger_rules(self, category: TagName) -> CategoryRules:
        """What the tagger follows there now. Raises 404 not_found for a tag that is no category."""
        settings = self.category(category)
        return CategoryRules(category, self._access.matching(settings.skip), self._access.matching(settings.never))

    def restore_defaults(self) -> None:
        """The numbers of both models and the cores; the main switch stays."""
        self._settings.set(NUMBERS_SETTING, None)
        self._settings.set(CORES_SETTING, None)
        self._changed()

    def restore_category_defaults(self, category: TagName) -> None:
        """Its picture model and terms; its mode stays. Raises 404 not_found for a tag that is no category."""
        self._check_category(category)
        with self._database.session() as session:
            category_id = _tag_id(session, category)
            row = session.get(AutoTagCategory, category_id)
            if row is None:  # never changed: it has the defaults
                return

            row.model = None
            _replace_terms(session, category_id, {"skip": [], "never": DEFAULT_NEVER})
            session.commit()

        self._changed()

    def rewrite_terms(self, rewrite: Callable[[str], str | None]) -> None:
        """After a tag rename or delete, as restricted tags are rewritten, so that a term never names less."""
        with self._database.session() as session:
            terms: dict[tuple[int, str], list[str]] = {}
            for row in session.scalars(select(AutoTagTerm)):
                terms.setdefault((row.category_tag_id, row.kind), []).append(row.term)

            for (category_id, kind), old_terms in terms.items():
                new_terms = self._access.rewritten_terms(old_terms, rewrite)
                if new_terms != sorted(old_terms):
                    _replace_terms(session, category_id, {kind: new_terms})

            session.commit()

    def follow_category_rename(self, old_category: TagName, new_category: TagName) -> None:
        """Before the old category tag goes: its settings go to the new one, unless that has settings of its own (a
        merge into a category set up already)."""
        with self._database.session() as session:
            old_id = _tag_id(session, old_category)
            new_id = _tag_id(session, new_category)
            if old_id is None or new_id is None or session.get(AutoTagCategory, new_id) is not None:
                return

            session.execute(
                update(AutoTagCategory).where(AutoTagCategory.category_tag_id == old_id).values(category_tag_id=new_id)
            )
            session.commit()

    def _category_settings(self, category: TagName) -> CategorySettings:
        with self._database.session() as session:
            category_id = _tag_id(session, category)
            row = None if category_id is None else session.get(AutoTagCategory, category_id)
            if row is None:
                return CategorySettings(category, "off", None, [], list(DEFAULT_NEVER))

            terms = session.execute(
                select(AutoTagTerm.kind, AutoTagTerm.term)
                .where(AutoTagTerm.category_tag_id == category_id)
                .order_by(AutoTagTerm.term)
            ).all()
            return CategorySettings(
                category,
                row.mode,
                row.model,
                [term for kind, term in terms if kind == "skip"],
                [term for kind, term in terms if kind == "never"],
            )

    def _check_possible(self) -> None:
        """Not recommended is still allowed, and so is anything while the check runs: the tagger waits for it."""
        hardware = self._hardware()
        if hardware is not None and hardware.suitability == Suitability.NOT_POSSIBLE:
            raise Problem(
                409, "auto_tagging_not_possible", "Auto tagging is not possible", "; ".join(hardware.shortfalls)
            )

    def _category_names(self) -> list[str]:
        return self._tags.fixed_values().get(CATEGORY_NAMESPACE, [])

    def _check_category(self, category: TagName) -> None:
        if category.namespace != CATEGORY_NAMESPACE or category.name not in self._category_names():
            raise Problem(404, "not_found", "Not found", f"There is no category {category}.")


def _tag_id(session: Session, tag: TagName) -> int | None:
    return session.scalar(
        select(Tag.id)
        .join(Namespace)
        .where(Namespace.name == tag.namespace, Tag.name == tag.name, Tag.owner_id.is_(None))
    )


def _replace_terms(session: Session, category_id: int, terms: dict[str, list[str]]) -> None:
    for kind, kind_terms in terms.items():
        session.execute(
            delete(AutoTagTerm).where(AutoTagTerm.category_tag_id == category_id, AutoTagTerm.kind == kind)
        )
        session.add_all(AutoTagTerm(category_tag_id=category_id, kind=kind, term=term) for term in kind_terms)


def _check_numbers(model: str, numbers: ModelNumbers, field_prefix: str = "") -> None:
    if model not in PICTURE_MODELS:
        raise validation_error("model", f"One of {', '.join(PICTURE_MODELS)}")

    _check_within(f"{field_prefix}min_examples", numbers.min_examples, MIN_EXAMPLES_LIMITS)
    _check_within(f"{field_prefix}min_accuracy", numbers.min_accuracy, MIN_ACCURACY_LIMITS)


def _check_within(field: str, value: int, limits: tuple[int, int]) -> None:
    low, high = limits
    if not low <= value <= high:
        raise validation_error(field, f"From {low} to {high}")
