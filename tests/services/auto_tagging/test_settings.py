# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The admin's auto tagging settings: the main switch, the numbers of each picture model, and each category's mode,
picture model and terms, which follow renames of their tags and of the category itself."""

import os
from pathlib import Path

import pytest

from photobook_db.db import Database
from photobook_db.services.search import MAX_TERMS
from photobook_db.services.auto_tagging import (
    AutoTaggingSettings,
    CategorySettings,
    HardwareCheck,
    ModelNumbers,
    Suitability,
)
from photobook_db.services.auto_tagging._availability import GIB, Machine
from photobook_db.services.tags import TagName

from ...helpers import raised_problem
from ..media.origins_library import Library
from .settings_changes import change_cores, change_numbers

SCRAPS = TagName("category", "scraps")  # a category of the admin's, with a name no code knows


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    started = Library(database, tmp_path)
    started.tag_admin.create_tag(str(SCRAPS))
    return started


def category(library: Library, name: str) -> CategorySettings:
    return library.auto_tagging.category(TagName("category", name))


# The main switch and the numbers


def test_auto_tagging_is_on_until_turned_off(library: Library) -> None:
    settings = library.auto_tagging
    assert settings.is_on()

    settings.turn(False)
    assert not settings.is_on()

    settings.turn(True)
    assert settings.is_on()


def test_each_model_has_its_own_numbers(library: Library) -> None:
    settings = library.auto_tagging
    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(60, 90), ModelNumbers(100, 90))

    change_numbers(settings, "drawings", 40, 85)
    change_numbers(settings, "photos", 150, 95)

    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(40, 85), ModelNumbers(150, 95))


@pytest.mark.parametrize(
    ("min_examples", "min_accuracy", "field"),
    [
        (19, 90, "drawings.min_examples"),
        (10_001, 90, "drawings.min_examples"),
        (60, 49, "drawings.min_accuracy"),
        (60, 100, "drawings.min_accuracy"),
    ],
)
def test_numbers_out_of_their_limits_are_refused(
    library: Library, min_examples: int, min_accuracy: int, field: str
) -> None:
    problem = raised_problem(lambda: change_numbers(library.auto_tagging, "drawings", min_examples, min_accuracy))

    assert (problem.code, problem.extra["errors"][0]["field"]) == ("validation_error", field)
    assert library.auto_tagging.numbers("drawings") == ModelNumbers(60, 90)


@pytest.mark.parametrize(("min_examples", "min_accuracy"), [(20, 50), (10_000, 99)])
def test_the_limits_themselves_are_allowed(library: Library, min_examples: int, min_accuracy: int) -> None:
    change_numbers(library.auto_tagging, "drawings", min_examples, min_accuracy)

    assert library.auto_tagging.numbers("drawings") == ModelNumbers(min_examples, min_accuracy)


def test_an_unknown_model_has_no_numbers(library: Library) -> None:
    problem = raised_problem(lambda: change_numbers(library.auto_tagging, "paintings", 60, 90))

    assert problem.extra["errors"][0]["field"] == "model"


def test_a_category_under_automatic_is_compared_first_at_the_lowest_minimum(library: Library) -> None:
    settings = library.auto_tagging
    assert settings.lowest_min_examples() == 60

    change_numbers(settings, "drawings", 150, 90)

    assert settings.lowest_min_examples() == 100


# Categories


def test_every_category_is_off_at_first_with_ratings_never_added(library: Library) -> None:
    categories = library.auto_tagging.categories()

    assert [one.category.name for one in categories] == ["photo", "artwork", "scraps"]
    assert all(
        (one.mode, one.model, one.skip, one.never) == ("off", None, [], ["rating:*"]) for one in categories
    )


def test_a_categorys_settings_are_saved_as_restricted_tags_are_written(library: Library) -> None:
    saved = library.auto_tagging.change_category(SCRAPS, "learning", "photos", ["Sketch", "meta:low_res"], [])

    assert saved == CategorySettings(SCRAPS, "learning", "photos", ["general:sketch", "meta:low_res"], [])
    assert category(library, "scraps") == saved
    assert category(library, "artwork").mode == "off"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"mode": "sometimes"}, "mode"),
        ({"model": "paintings"}, "model"),
        ({"skip": ["general:sketch", "a b (c"]}, "skip.1"),
        ({"never": ["hero|villain"]}, "never.0"),
        ({"skip": [f"general:tag_{index}" for index in range(MAX_TERMS + 1)]}, "skip"),
    ],
)
@pytest.mark.parametrize("method", ["change_category", "check_category"])
def test_a_wrong_setting_names_its_field_and_changes_nothing(
    library: Library, change: dict, field: str, method: str
) -> None:
    settings = {"mode": "tagging", "model": None, "skip": [], "never": ["rating:*"], **change}

    problem = raised_problem(lambda: getattr(library.auto_tagging, method)(SCRAPS, **settings))

    assert problem.extra["errors"][0]["field"] == field
    assert category(library, "scraps").mode == "off"


def test_checking_a_categorys_settings_changes_nothing(library: Library) -> None:
    heard: list[bool] = []
    library.auto_tagging.add_listener(lambda: heard.append(True))

    library.auto_tagging.check_category(SCRAPS, "tagging", "photos", ["general:sketch"], [])

    scraps = category(library, "scraps")
    assert (scraps.mode, scraps.model, scraps.skip, heard) == ("off", None, [], [])


@pytest.mark.parametrize("tag", [TagName("category", "unknown"), TagName("general", "photo")])
def test_a_tag_that_is_no_category_is_not_found(library: Library, tag: TagName) -> None:
    assert raised_problem(lambda: library.auto_tagging.category(tag)).status == 404
    assert raised_problem(lambda: library.auto_tagging.change_category(tag, "off", None, [], [])).status == 404
    assert raised_problem(lambda: library.auto_tagging.check_category(tag, "off", None, [], [])).status == 404


def test_restoring_the_defaults_resets_the_numbers_but_not_the_switch_or_the_categories(library: Library) -> None:
    settings = library.auto_tagging
    settings.turn(False)
    change_numbers(settings, "photos", 150, 95)
    settings.change_category(SCRAPS, "tagging", "drawings", ["general:sketch"], [])

    settings.restore_defaults()

    assert not settings.is_on()
    assert settings.numbers("photos") == ModelNumbers(100, 90)
    assert category(library, "scraps") == CategorySettings(SCRAPS, "tagging", "drawings", ["general:sketch"], [])


def test_restoring_a_categorys_defaults_keeps_its_mode_and_the_others(library: Library) -> None:
    settings = library.auto_tagging
    library.tag_admin.create_tag("category:notes")
    notes = TagName("category", "notes")
    settings.change_category(SCRAPS, "tagging", "drawings", ["general:sketch"], [])
    settings.change_category(notes, "learning", "photos", [], ["general:*"])

    settings.restore_category_defaults(SCRAPS)

    assert category(library, "scraps") == CategorySettings(SCRAPS, "tagging", None, [], ["rating:*"])
    assert category(library, "notes") == CategorySettings(notes, "learning", "photos", [], ["general:*"])


def test_restoring_the_defaults_of_a_category_never_changed_changes_nothing(library: Library) -> None:
    library.auto_tagging.restore_category_defaults(SCRAPS)

    assert category(library, "scraps") == CategorySettings(SCRAPS, "off", None, [], ["rating:*"])


def test_restoring_the_defaults_of_a_tag_that_is_no_category_is_not_found(library: Library) -> None:
    problem = raised_problem(lambda: library.auto_tagging.restore_category_defaults(TagName("general", "scraps")))

    assert problem.code == "not_found"


# Renames


def test_terms_follow_a_renamed_tag_and_lose_a_deleted_one(library: Library) -> None:
    library.add_media("red", ("general:sketch", "general:draft"))
    library.auto_tagging.change_category(SCRAPS, "learning", None, ["general:sketch", "general:draft"], ["rating:*"])

    library.rename("general:sketch", "general:doodle")
    library.tag_admin.delete_tag(TagName("general", "draft"), None)

    assert category(library, "scraps").skip == ["general:doodle"]


def test_a_renamed_category_keeps_its_settings(library: Library) -> None:
    library.auto_tagging.change_category(SCRAPS, "tagging", "photos", ["general:sketch"], [])

    library.rename("category:scraps", "category:notes")

    assert category(library, "photo").mode == "off"

    renamed = category(library, "notes")
    assert (renamed.mode, renamed.model, renamed.skip, renamed.never) == ("tagging", "photos", ["general:sketch"], [])


@pytest.mark.parametrize("target_set_up", [True, False])
def test_a_category_merged_into_another_keeps_the_others_settings_if_it_has_any(
    library: Library, target_set_up: bool
) -> None:
    library.auto_tagging.change_category(SCRAPS, "tagging", "photos", ["general:sketch"], [])
    if target_set_up:
        library.auto_tagging.change_category(TagName("category", "artwork"), "learning", None, [], ["rating:*"])

    library.rename("category:scraps", "category:artwork")

    merged = category(library, "artwork")
    expected = ("learning", None) if target_set_up else ("tagging", "photos")
    assert (merged.mode, merged.model) == expected


def test_a_deleted_category_takes_its_settings_and_a_new_one_of_its_name_starts_off(library: Library) -> None:
    library.auto_tagging.change_category(SCRAPS, "tagging", "photos", [], [])

    library.tag_admin.delete_tag(SCRAPS, None)
    library.tag_admin.create_tag(str(SCRAPS))

    assert category(library, "scraps").mode == "off"


# Cores


def settings_on(library: Library, cores: int) -> AutoTaggingSettings:
    """As on a computer whose check found so many cores for the server."""
    check = HardwareCheck(Suitability.SUITABLE, Machine("x86_64", True, cores, 8 * GIB, GIB), {}, [])
    return AutoTaggingSettings(library.database, library.settings, library.tags, library.access, lambda: check)


def test_the_tagger_has_one_core_unless_the_admin_gives_it_more(library: Library) -> None:
    settings = settings_on(library, 8)
    assert (settings.cores(), settings.max_cores()) == (1, 4)

    change_cores(settings, 4)

    assert settings.cores() == 4


@pytest.mark.parametrize("cores", [0, 5])
def test_at_most_half_of_the_computers_cores(library: Library, cores: int) -> None:
    problem = raised_problem(lambda: change_cores(settings_on(library, 9), cores))

    assert problem.extra["errors"][0]["field"] == "cores"


def test_a_computer_with_fewer_cores_now_gets_what_it_has(library: Library) -> None:
    change_cores(settings_on(library, 8), 4)

    assert settings_on(library, 4).cores() == 2
    assert settings_on(library, 1).max_cores() == 1


@pytest.mark.parametrize(("usable", "limit"), [(7, 3), (1, 1)])
def test_before_the_check_the_limit_is_half_of_this_processs_cores(
    library: Library, monkeypatch: pytest.MonkeyPatch, usable: int, limit: int
) -> None:
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(usable)))

    assert library.auto_tagging.max_cores() == limit


def test_restoring_the_defaults_gives_one_core_again(library: Library) -> None:
    settings = settings_on(library, 8)
    change_cores(settings, 3)

    settings.restore_defaults()

    assert settings.cores() == 1
