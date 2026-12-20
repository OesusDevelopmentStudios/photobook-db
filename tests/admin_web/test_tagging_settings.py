# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Settings → Tagging, only in the auto-tagging edition: the main switch, This computer, the tagger's cores and each
picture model's numbers, and their Restore Defaults."""

import re

import pytest
from fastapi.testclient import TestClient

from photobook_db.admin_web.settings import SECTIONS
from photobook_db.services.auto_tagging import HardwareCheck, ModelNumbers, Suitability

from .conftest import MACHINE, SCRAPS, Edition, live_parts, post
from .test_settings import search_index, sidebar

SECTION = "/admin/settings?section=tagging"


def section_of(edition: Edition) -> str:
    response = edition.browser.get(SECTION)
    assert response.status_code == 200
    return response.text


def form_of(page: str, action: str) -> str:
    match = re.search(rf'<form method="post" action="/admin/settings/tagging/{action}">.*?</form>', page, re.DOTALL)
    assert match is not None, f"no form {action}"
    return match[0]


def numbers_fields(cores: str = "2", **changed: str) -> dict[str, str]:
    fields = {"cores": cores, "drawings_min_examples": "40", "drawings_min_accuracy": "85",
              "photos_min_examples": "200", "photos_min_accuracy": "95"}
    return fields | changed


def test_the_standard_edition_has_no_tagging_settings(admin_browser: TestClient) -> None:
    assert "Tagging" not in [name for name, _current in sidebar(admin_browser.get("/admin/settings").text)]
    assert admin_browser.get(SECTION).status_code == 404
    assert admin_browser.get("/admin/settings/tagging/restore").status_code == 404

    forms = {"switch": {"on": "false"}, "numbers": numbers_fields(), "restore": {}}
    answers = {name: post(admin_browser, f"/admin/settings/tagging/{name}", **fields) for name, fields in forms.items()}
    assert {name: answer.status_code for name, answer in answers.items()} == dict.fromkeys(forms, 404)
    assert admin_browser.app.state.auto_tagging.is_on()


def test_the_section_comes_after_library(edition: Edition) -> None:
    names = [name for name, _current in sidebar(section_of(edition))]

    assert names == ["General", "Uploads", "Library", "Tagging", "Updates", "Server"]
    assert ("Tagging", True) in sidebar(section_of(edition))


def test_every_setting_of_the_section_can_be_searched_for(edition: Edition) -> None:
    page = section_of(edition)

    on_the_page = re.findall(r'class="(?:[\w-]+ )?setting" id="([\w-]+)"', page)
    assert on_the_page == ["tagging-switch", "tagging-computer", "tagging-cores", "tagging-numbers"]
    indexed = search_index(page)
    assert [setting_id for key, setting_id, _keywords, _label in indexed if key == "tagging"] == on_the_page
    sections = [key for key, _setting_id, _keywords, _label in indexed]
    assert sorted(set(sections), key=sections.index) == list(SECTIONS)  # in the sidebar's order


def test_not_possible_shows_the_reason_and_nothing_else(edition: Edition) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["no models"])

    page = section_of(edition)

    assert "Not possible on this computer:\n            no models." in page
    assert "/admin/settings/tagging/" not in page
    assert "tagging.js" not in page


@pytest.mark.parametrize("section", ["tagging", "general"])
def test_where_it_is_not_possible_the_search_knows_only_the_reason(edition: Edition, section: str) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["no models"])

    page = edition.browser.get(f"/admin/settings?section={section}").text

    indexed = [setting_id for key, setting_id, _keywords, _label in search_index(page) if key == "tagging"]
    assert indexed == ["tagging-switch"]
    if section == "tagging":
        assert re.findall(r'class="(?:[\w-]+ )?setting" id="([\w-]+)"', page) == indexed


# This computer


def test_the_computer_updates_itself(edition: Edition) -> None:
    page = section_of(edition)

    assert (
        '<script src="/admin/static/tagging.js" data-progress-url="/admin/tagging/progress"\n'
        '        data-page-url="/admin/settings?section=tagging" defer></script>'
    ) in page
    assert "Drawings 1.3 s per picture · Photos 0.11 s per picture" in live_parts(page)["live-computer"]
    assert set(live_parts(page)) == {"live-computer"}


def test_not_recommended_lists_what_the_computer_lacks_and_the_forms_stay(edition: Edition) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_RECOMMENDED, MACHINE, {"drawings": 5.5}, ["4 cores", "4 GB"])

    page = section_of(edition)

    assert "Not recommended: 4 cores; 4 GB" in live_parts(page)["live-computer"]
    assert form_of(page, "switch") and form_of(page, "numbers")


def test_while_the_check_runs_the_section_says_so(edition: Edition) -> None:
    edition.hardware = None

    assert "Checking…" in live_parts(section_of(edition))["live-computer"]


# The main switch


def test_the_switch_turns_auto_tagging_off_and_on(edition: Edition) -> None:
    answer = post(edition.browser, "/admin/settings/tagging/switch", on="false")

    assert answer.headers["location"] == "/admin/settings?section=tagging&saved=true"
    assert not edition.settings.is_on()
    page = edition.browser.get(answer.headers["location"]).text
    assert 'value="false" checked' in form_of(page, "switch")
    assert '<p class="success" role="status">Saved.' in page

    post(edition.browser, "/admin/settings/tagging/switch", on="true")
    assert edition.settings.is_on()


def test_the_switch_cannot_be_turned_on_where_it_is_not_possible(edition: Edition) -> None:
    edition.settings.turn(False)
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["no models"])

    answer = post(edition.browser, "/admin/settings/tagging/switch", on="true")

    assert answer.status_code == 409
    assert not edition.settings.is_on()


# Cores and numbers


def test_the_cores_and_the_numbers_are_saved_together(edition: Edition) -> None:
    answer = post(edition.browser, "/admin/settings/tagging/numbers", **numbers_fields())

    assert answer.headers["location"] == "/admin/settings?section=tagging&saved=true"
    settings = edition.settings
    assert settings.cores() == 2
    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(40, 85), ModelNumbers(200, 95))
    numbers = form_of(edition.browser.get(answer.headers["location"]).text, "numbers")
    assert "<option selected>2</option>" in numbers
    assert 'value="200" aria-label="Photos: human examples"' in numbers


def test_the_cores_offered_are_one_to_half_of_the_computers(edition: Edition) -> None:
    options = re.findall(r"<option(?: selected)?>(\d+)</option>", form_of(section_of(edition), "numbers"))

    assert options == ["1", "2", "3", "4"]  # 8 cores


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"photos_min_accuracy": "100"}, "Photos, Right at least: From 50 to 99."),
        ({"drawings_min_examples": "19"}, "Drawings, Human examples: From 20 to 10000."),
        ({"cores": "5"}, "CPU cores: From 1 to 4."),
    ],
)
def test_a_number_out_of_its_limits_changes_nothing_and_keeps_what_was_typed(
    edition: Edition, changed: dict[str, str], message: str
) -> None:
    answer = post(edition.browser, "/admin/settings/tagging/numbers", **numbers_fields(**changed))

    assert answer.status_code == 422
    assert f'<p class="error" role="alert">{message}</p>' in answer.text
    assert 'value="200" aria-label="Photos: human examples"' in form_of(answer.text, "numbers")
    settings = edition.settings
    assert settings.cores() == 1
    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(60, 90), ModelNumbers(100, 90))


# Restore Defaults


def test_restore_defaults_asks_first(edition: Edition) -> None:
    assert 'href="/admin/settings/tagging/restore">Restore Defaults…</a>' in form_of(section_of(edition), "numbers")

    page = edition.browser.get("/admin/settings/tagging/restore").text

    assert "Restore the tagging defaults?" in page
    assert "60 human examples, right at least 90%" in page and "100 human examples, right at least 90%" in page
    assert '<form method="post" action="/admin/settings/tagging/restore">' in page


def test_restore_defaults_resets_the_section_but_the_switch_and_the_categories(edition: Edition) -> None:
    settings = edition.settings
    settings.change_numbers_and_cores({"drawings": ModelNumbers(40, 85), "photos": ModelNumbers(200, 95)}, 3)
    settings.change_category(SCRAPS, "tagging", "photos", ["general:sketch"], [])
    settings.turn(False)

    answer = post(edition.browser, "/admin/settings/tagging/restore")

    assert answer.headers["location"] == "/admin/settings?section=tagging&saved=true"
    assert settings.cores() == 1
    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(60, 90), ModelNumbers(100, 90))
    scraps = settings.category(SCRAPS)
    assert (scraps.mode, scraps.model, scraps.skip, scraps.never) == ("tagging", "photos", ["general:sketch"], [])
    assert not settings.is_on()


# Turning auto tagging off


def test_turning_off_asks_first_if_there_are_automatic_tags(edition: Edition) -> None:
    edition.tagger.automatic[None] = 1

    answer = post(edition.browser, "/admin/settings/tagging/switch", on="false")

    assert answer.status_code == 200
    assert "Turn auto tagging off?" in answer.text
    assert "1 photo or video has automatic tags." in answer.text
    assert '<form method="post" action="/admin/settings/tagging/switch">' in answer.text
    assert '<input type="hidden" name="on" value="false">' in answer.text
    assert 'href="/admin/settings?section=tagging">Cancel</a>' in answer.text
    assert edition.settings.is_on()
    assert edition.tagger.removed == []


@pytest.mark.parametrize(("answer", "removed"), [("keep", []), ("remove", [None])])
def test_the_answer_turns_it_off_and_keeps_or_removes_every_automatic_tag(
    edition: Edition, answer: str, removed: list[None]
) -> None:
    edition.tagger.automatic[None] = 1

    response = post(edition.browser, "/admin/settings/tagging/switch", on="false", automatic_tags=answer)

    assert response.headers["location"] == "/admin/settings?section=tagging&saved=true"
    assert not edition.settings.is_on()
    assert edition.tagger.removed == removed


def test_no_question_without_automatic_tags_or_when_it_is_off_already(edition: Edition) -> None:
    assert post(edition.browser, "/admin/settings/tagging/switch", on="false").status_code == 303

    edition.tagger.automatic[None] = 1
    assert post(edition.browser, "/admin/settings/tagging/switch", on="false").status_code == 303
    answer = post(edition.browser, "/admin/settings/tagging/switch", on="false", automatic_tags="remove")
    assert answer.status_code == 303
    assert edition.tagger.removed == []


def test_turning_on_removes_nothing(edition: Edition) -> None:
    edition.settings.turn(False)
    edition.tagger.automatic[None] = 1

    post(edition.browser, "/admin/settings/tagging/switch", on="true", automatic_tags="remove")

    assert edition.settings.is_on()
    assert edition.tagger.removed == []
