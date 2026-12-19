# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The Auto Tagging page: only in the auto-tagging edition; its forms, and the parts the tagger changes, which its
script fetches again."""

import re
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from photobook_db.admin_web.auto_tagging import MODEL_KINDS, MODEL_NAMES
from photobook_db.services.auto_tagging import (
    PICTURE_MODELS,
    AutoTaggingSettings,
    CategoryState,
    HardwareCheck,
    Machine,
    ModelNumbers,
    Suitability,
    TagResult,
)
from photobook_db.services.auto_tagging._availability import GIB
from photobook_db.services.tags import TagName

from .conftest import post
from .test_menu import tabs_in

SCRAPS = TagName("category", "scraps")  # categories of the admin's, with names no code knows
SKETCHBOOK = TagName("category", "sketchbook")
MACHINE = Machine("x86_64", True, 8, 16 * GIB, 100 * GIB)
SUITABLE = HardwareCheck(Suitability.SUITABLE, MACHINE, {"drawings": 1.29, "photos": 0.114}, [])


@dataclass
class FakeTagger:
    states: dict[TagName, CategoryState] = field(default_factory=dict)

    def state(self, category: TagName) -> CategoryState:
        return self.states.get(category, CategoryState())


@dataclass
class Edition:
    """The auto-tagging edition: the browser, a stand-in for the tagger's thread, and this start's hardware check."""

    browser: TestClient
    tagger: FakeTagger
    hardware: HardwareCheck | None

    @property
    def settings(self) -> AutoTaggingSettings:
        return self.browser.app.state.auto_tagging

    def page(self) -> str:
        response = self.browser.get("/admin/auto-tagging")
        assert response.status_code == 200
        return response.text


@pytest.fixture
def edition(admin_browser: TestClient) -> Edition:
    state = admin_browser.app.state
    for category in (SCRAPS, SKETCHBOOK):
        state.tag_admin.create_tag(str(category))

    started = Edition(admin_browser, FakeTagger(), SUITABLE)
    state.auto_tagging = AutoTaggingSettings(
        state.database, state.settings, state.tags, state.access, lambda: started.hardware
    )
    state.auto_tagger = started.tagger
    return started


def form_of(page: str, form_id: str) -> str:
    match = re.search(rf'<form [^>]*id="{form_id}".*?</form>', page, re.DOTALL)
    assert match is not None, f"no form {form_id}"
    return match[0]


def live_parts(html: str) -> dict[str, str]:
    """Each part marked data-live, by its id."""
    parts = re.findall(r'(<(\w+) id="([^"]+)"[^>]* data-live[ >].*?</\2>)', html, re.DOTALL)
    return {part_id: part for part, _tag, part_id in parts}


def progress_of(page: str, category: TagName) -> str:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", live_parts(page)[f"progress-{category.name}"]))
    return text.strip()


def ready(examples: int) -> TagResult:
    return TagResult(examples, 0.93, 0.8, ready=True)


# The edition


def test_the_standard_edition_has_no_page(admin_browser: TestClient) -> None:
    assert "Auto Tagging" not in tabs_in(admin_browser.get("/admin").text)
    pages = ["/admin/auto-tagging", "/admin/auto-tagging/progress", "/admin/auto-tagging/restore"]
    assert {path: admin_browser.get(path).status_code for path in pages} == dict.fromkeys(pages, 404)

    forms = {
        "switch": {"on": "false"},
        "numbers": {"cores": "1", "drawings_min_examples": "60", "drawings_min_accuracy": "90",
                    "photos_min_examples": "100", "photos_min_accuracy": "90"},
        "restore": {},
        "category": {"category": "scraps", "mode": "off"},
    }
    answers = {name: post(admin_browser, f"/admin/auto-tagging/{name}", **fields) for name, fields in forms.items()}
    assert {name: answer.status_code for name, answer in answers.items()} == dict.fromkeys(forms, 404)
    assert admin_browser.app.state.auto_tagging.is_on()  # nothing changed


def test_the_menu_has_auto_tagging_after_namespaces(edition: Edition) -> None:
    page = edition.page()

    assert tabs_in(page) == ["Overview", "User Management", "Namespaces", "Auto Tagging", "Recovery"]
    assert '<a href="/admin/auto-tagging" aria-current="page">Auto Tagging</a>' in page


def test_every_picture_model_has_a_name_and_a_field_for_its_numbers(edition: Edition) -> None:
    numbers = form_of(edition.page(), "numbers")

    assert list(MODEL_KINDS) == list(MODEL_NAMES) == list(PICTURE_MODELS)
    for model in PICTURE_MODELS:
        assert f'name="{model}_min_examples"' in numbers
        assert f'name="{model}_min_accuracy"' in numbers


# This computer


def test_not_possible_shows_the_reason_and_nothing_else(edition: Edition) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["2 GB of memory at least", "no models"])

    page = edition.page()

    assert "Not possible on this computer: 2 GB of memory at least; no models." in page
    assert "<form" not in page.split("<main>")[1]
    assert "data-live" not in page  # so the script has nothing to update


def test_the_computer_shows_each_models_time_per_picture(edition: Edition) -> None:
    computer = live_parts(edition.page())["live-computer"]

    assert "Drawings 1.3 s per picture · Photos 0.11 s per picture" in computer
    assert "Not recommended" not in computer


def test_not_recommended_lists_what_the_computer_lacks_and_the_page_stays(edition: Edition) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_RECOMMENDED, MACHINE, {"drawings": 5.5}, ["4 cores", "4 GB"])

    page = edition.page()

    assert "Not recommended: 4 cores; 4 GB" in live_parts(page)["live-computer"]
    assert 'id="switch"' in page and f'id="category-{SCRAPS.name}"' in page


def test_while_the_check_runs_the_page_says_so_and_takes_changes(edition: Edition) -> None:
    edition.hardware = None

    assert "Checking…" in live_parts(edition.page())["live-computer"]
    answer = post(edition.browser, "/admin/auto-tagging/category", category=SCRAPS.name, mode="learning")
    assert answer.status_code == 303
    assert edition.settings.category(SCRAPS).mode == "learning"


# The main switch


def test_the_switch_turns_auto_tagging_off_and_on(edition: Edition) -> None:
    answer = post(edition.browser, "/admin/auto-tagging/switch", on="false")

    assert answer.headers["location"] == "/admin/auto-tagging?saved=switch#switch"
    assert not edition.settings.is_on()
    page = edition.browser.get(answer.headers["location"]).text
    assert 'value="false" checked' in form_of(page, "switch")
    assert "Saved." in form_of(page, "switch")
    assert "Saved." not in form_of(page, "numbers")

    post(edition.browser, "/admin/auto-tagging/switch", on="true")
    assert edition.settings.is_on()


def test_the_switch_cannot_be_turned_on_where_it_is_not_possible(edition: Edition) -> None:
    edition.settings.turn(False)
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["no models"])

    answer = post(edition.browser, "/admin/auto-tagging/switch", on="true")

    assert answer.status_code == 409
    assert not edition.settings.is_on()


# Cores and numbers


def numbers_fields(cores: str = "2", **changed: str) -> dict[str, str]:
    fields = {"cores": cores, "drawings_min_examples": "40", "drawings_min_accuracy": "85",
              "photos_min_examples": "200", "photos_min_accuracy": "95"}
    return fields | changed


def test_the_cores_and_the_numbers_are_saved_together(edition: Edition) -> None:
    answer = post(edition.browser, "/admin/auto-tagging/numbers", **numbers_fields())

    assert answer.headers["location"] == "/admin/auto-tagging?saved=numbers#numbers"
    settings = edition.settings
    assert settings.cores() == 2
    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(40, 85), ModelNumbers(200, 95))
    numbers = form_of(edition.browser.get(answer.headers["location"]).text, "numbers")
    assert "<option selected>2</option>" in numbers
    assert 'value="200" aria-label="Photos: human examples"' in numbers
    assert "Saved." in numbers


def test_the_cores_offered_are_one_to_half_of_the_computers(edition: Edition) -> None:
    options = re.findall(r"<option(?: selected)?>(\d+)</option>", form_of(edition.page(), "numbers"))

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
    answer = post(edition.browser, "/admin/auto-tagging/numbers", **numbers_fields(**changed))

    assert answer.status_code == 422
    numbers = form_of(answer.text, "numbers")
    assert message in numbers
    assert 'value="200" aria-label="Photos: human examples"' in numbers
    settings = edition.settings
    assert settings.cores() == 1
    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(60, 90), ModelNumbers(100, 90))


# Restore Defaults


def test_restore_defaults_asks_first(edition: Edition) -> None:
    assert 'href="/admin/auto-tagging/restore">Restore Defaults…</a>' in form_of(edition.page(), "numbers")

    page = edition.browser.get("/admin/auto-tagging/restore").text

    assert "Restore the defaults?" in page
    assert "60 human examples, right at least 90%" in page and "100 human examples, right at least 90%" in page
    assert "<code>rating:*</code>" in page
    assert '<form method="post" action="/admin/auto-tagging/restore">' in page


def test_restore_defaults_resets_the_page_but_the_switch_and_the_modes(edition: Edition) -> None:
    settings = edition.settings
    settings.change_numbers_and_cores({"drawings": ModelNumbers(40, 85), "photos": ModelNumbers(200, 95)}, 3)
    settings.change_category(SCRAPS, "tagging", "photos", ["general:sketch"], [])
    settings.turn(False)

    answer = post(edition.browser, "/admin/auto-tagging/restore")

    assert answer.headers["location"] == "/admin/auto-tagging?saved=numbers#numbers"
    assert settings.cores() == 1
    assert (settings.numbers("drawings"), settings.numbers("photos")) == (ModelNumbers(60, 90), ModelNumbers(100, 90))
    scraps = settings.category(SCRAPS)
    assert (scraps.mode, scraps.model, scraps.skip, scraps.never) == ("tagging", None, [], ["rating:*"])
    assert not settings.is_on()


# The categories


def test_every_category_has_a_form_in_their_order(edition: Edition) -> None:
    page = edition.page()

    in_order = [settings.category.name for settings in edition.settings.categories()]
    assert in_order[-2:] == [SCRAPS.name, SKETCHBOOK.name]  # after those the server starts with
    assert re.findall(r'<form [^>]*id="category-([^"]+)"', page) == in_order
    scraps = form_of(page, f"category-{SCRAPS.name}")
    assert f'<input type="hidden" name="category" value="{SCRAPS.name}">' in scraps
    assert re.findall(r'name="mode" value="(\w+)"', scraps) == ["off", "learning", "tagging"]
    assert 'value="off" checked' in scraps
    assert '<option value="" selected>Automatic</option>' in scraps
    assert "Drawings: WD ViT Tagger v3" in scraps and "Photos: DINOv2 small" in scraps
    assert re.search(r'<textarea name="never"[^>]*>rating:\*</textarea>', scraps)


def test_a_server_without_categories_links_to_the_namespace(admin_browser: TestClient) -> None:
    state = admin_browser.app.state
    state.auto_tagger = FakeTagger()
    for settings in state.auto_tagging.categories():
        state.tag_admin.delete_tag(settings.category, None)

    page = admin_browser.get("/admin/auto-tagging").text

    assert 'No values in <a href="/admin/namespaces/category/tags">category</a>.' in page


def test_a_category_is_saved_with_one_term_per_line(edition: Edition) -> None:
    fields = {"mode": "learning", "model": "photos", "skip": "general:sketch\r\n\r\ngeneral:wip  \r\n",
              "never": "rating:*\ncharacter:*"}

    answer = post(edition.browser, "/admin/auto-tagging/category", category=SCRAPS.name, **fields)

    assert answer.headers["location"] == f"/admin/auto-tagging?saved={SCRAPS}#category-{SCRAPS.name}"
    scraps = edition.settings.category(SCRAPS)
    assert (scraps.mode, scraps.model) == ("learning", "photos")
    assert (scraps.skip, scraps.never) == (["general:sketch", "general:wip"], ["character:*", "rating:*"])
    assert edition.settings.category(SKETCHBOOK).mode == "off"
    page = edition.browser.get(answer.headers["location"]).text
    form = form_of(page, f"category-{SCRAPS.name}")
    assert "Saved." in form and "Saved." not in form_of(page, f"category-{SKETCHBOOK.name}")
    assert re.search(r'<textarea name="skip"[^>]*>general:sketch\ngeneral:wip</textarea>', form)
    assert '<option value="photos" selected>' in form


def test_automatic_is_sent_as_an_empty_model(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", "photos", [], [])

    post(edition.browser, "/admin/auto-tagging/category", category=SCRAPS.name, mode="learning", model="")

    assert edition.settings.category(SCRAPS).model is None


def test_a_wrong_term_names_its_line_changes_nothing_and_keeps_what_was_typed(edition: Edition) -> None:
    skip = "general:sketch\n\nno such tag\n"

    answer = post(edition.browser, "/admin/auto-tagging/category", category=SCRAPS.name, mode="tagging",
                  skip=skip, never="")

    assert answer.status_code == 422
    form = form_of(answer.text, f"category-{SCRAPS.name}")
    assert "Skip items with, line 3: One tag, e.g. rating:private" in form
    assert re.search(r'<textarea name="skip"[^>]*>general:sketch\n\nno such tag\n</textarea>', form)
    assert 'value="tagging" checked' in form
    assert edition.settings.category(SCRAPS).mode == "off"
    sketchbook = form_of(answer.text, f"category-{SKETCHBOOK.name}")  # shows what is stored
    assert "One tag" not in sketchbook
    assert re.search(r'<textarea name="skip"[^>]*></textarea>', sketchbook)
    assert 'value="off" checked' in sketchbook


def test_a_category_that_is_gone_is_not_found(edition: Edition) -> None:
    answer = post(edition.browser, "/admin/auto-tagging/category", category="no-such-category", mode="learning")

    assert answer.status_code == 404
    assert "There is no category category:no-such-category." in answer.text


def test_a_mode_other_than_off_is_refused_where_it_is_not_possible(edition: Edition) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["no models"])

    answer = post(edition.browser, "/admin/auto-tagging/category", category=SCRAPS.name, mode="learning")

    assert answer.status_code == 409
    assert edition.settings.category(SCRAPS).mode == "off"


# What the tagger did


def test_progress_follows_the_mode_the_switch_and_the_tagger(edition: Edition) -> None:
    settings = edition.settings
    assert progress_of(edition.page(), SCRAPS) == ""  # off

    settings.change_category(SCRAPS, "learning", None, [], [])
    assert progress_of(edition.page(), SCRAPS) == "Waiting"

    edition.tagger.states[SCRAPS] = CategoryState(pictures=20_647, unread=8_247)
    assert progress_of(edition.page(), SCRAPS) == "Read 12,400 of 20,647"

    tags = {"general:house": ready(127), "general:tree": TagResult(80, 0.71, 0.5, ready=False), "a": ready(60)}
    edition.tagger.states[SCRAPS] = CategoryState(
        learned_at=1.0, pictures=20_647, tags=tags, additions={"general:house": 840, "a": 400}
    )
    assert progress_of(edition.page(), SCRAPS) == "Read 20,647 of 20,647 · 2 of 3 tags ready · would add 1,240"

    settings.change_category(SCRAPS, "tagging", None, [], [])
    assert progress_of(edition.page(), SCRAPS).endswith("· added 1,240")

    settings.turn(False)
    assert progress_of(edition.page(), SCRAPS) == "Auto tagging is off"


def test_the_model_now_is_shown_under_automatic_only(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    edition.tagger.states[SCRAPS] = CategoryState(model="drawings")
    assert ">now: Drawings (WD ViT Tagger v3)</span>" in live_parts(edition.page())[f"model-now-{SCRAPS.name}"]

    edition.settings.change_category(SCRAPS, "learning", "photos", [], [])
    assert "now:" not in live_parts(edition.page())[f"model-now-{SCRAPS.name}"]


def test_the_progress_address_serves_the_pages_live_parts_alone(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    edition.tagger.states[SCRAPS] = CategoryState(model="photos", pictures=100, unread=40)
    page = edition.page()

    response = edition.browser.get("/admin/auto-tagging/progress")

    assert response.status_code == 200
    assert "<form" not in response.text
    expected_ids = {"live-computer"} | {f"{part}-{settings.category.name}" for part in ("progress", "model-now")
                                        for settings in edition.settings.categories()}
    assert set(live_parts(page)) == expected_ids
    assert live_parts(response.text) == live_parts(page)

    edition.tagger.states[SCRAPS] = CategoryState(model="photos", pictures=100, unread=10)
    assert "Read 90 of 100" in live_parts(edition.browser.get("/admin/auto-tagging/progress").text)["progress-scraps"]


def test_the_progress_address_needs_a_login(edition: Edition) -> None:
    edition.browser.cookies.clear()

    response = edition.browser.get("/admin/auto-tagging/progress", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login")


def test_the_page_loads_its_script(edition: Edition) -> None:
    assert '<script src="/admin/static/auto-tagging-progress.js" defer></script>' in edition.page()

    script = edition.browser.get("/admin/static/auto-tagging-progress.js")
    assert script.status_code == 200
    assert "/admin/auto-tagging/progress" in script.text
