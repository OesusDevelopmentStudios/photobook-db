# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The Tagging page: only in the auto-tagging edition; one category at a time, its form, its Restore Defaults, and the
parts the tagger changes, which the page's script fetches again."""

import re

import pytest
from fastapi.testclient import TestClient

from photobook_db.admin_web._tagging import MODEL_KINDS, MODEL_NAMES
from photobook_db.admin_web.tagging import MODE_NAMES
from photobook_db.services.auto_tagging import AUTO_TAG_MODES, PICTURE_MODELS, CategoryState, HardwareCheck, Suitability
from photobook_db.services.auto_tagging._learning_requests import TagResult
from photobook_db.services.auto_tagging._service import TooFewExamples
from photobook_db.services.tags import TagName

from .conftest import MACHINE, SCRAPS, SKETCHBOOK, Edition, live_parts, post
from .test_menu import current_section, sections_in


def page_of(edition: Edition, category: TagName | None = None) -> str:
    response = edition.browser.get("/admin/tagging", params={} if category is None else {"category": category.name})
    assert response.status_code == 200
    return response.text


def category_form(page: str) -> str:
    match = re.search(r'<form method="post" action="/admin/tagging" id="category">.*?</form>', page, re.DOTALL)
    assert match is not None, "no category form"
    return match[0]


def progress_of(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", live_parts(page)["live-progress"])).strip()


def save(edition: Edition, category: TagName, **fields: str) -> object:
    return post(edition.browser, "/admin/tagging", category=category.name, **fields)


def ready(examples: int) -> TagResult:
    return TagResult(examples, 0.93, 0.8, ready=True)


# The edition


def test_the_standard_edition_has_no_tagging(admin_browser: TestClient) -> None:
    assert "Tagging" not in sections_in(admin_browser.get("/admin").text)
    pages = ["/admin/tagging", "/admin/tagging/progress", "/admin/tagging/restore?category=scraps"]
    assert {path: admin_browser.get(path).status_code for path in pages} == dict.fromkeys(pages, 404)

    forms = {"": {"category": "scraps", "mode": "off"}, "/restore": {"category": "scraps"}}
    answers = {path: post(admin_browser, f"/admin/tagging{path}", **fields) for path, fields in forms.items()}
    assert {path: answer.status_code for path, answer in answers.items()} == dict.fromkeys(forms, 404)


def test_the_menu_has_tagging_after_the_ratings(edition: Edition) -> None:
    page = page_of(edition)

    sections = sections_in(page)
    assert sections[sections.index("Ratings"):] == ["Ratings", "Tagging", "Duplicates", "Recovery", "Settings"]
    assert current_section(page) == "Tagging"


def test_the_modes_are_off_preview_and_on(edition: Edition) -> None:
    form = category_form(page_of(edition, SCRAPS))

    assert list(MODE_NAMES) == list(AUTO_TAG_MODES)
    assert re.findall(r'name="mode" value="(\w+)"[^>]*>\s*(\w+)</label>', form) == [
        ("off", "Off"), ("learning", "Preview"), ("tagging", "On")
    ]


def test_every_picture_model_has_a_name(edition: Edition) -> None:
    form = category_form(page_of(edition, SCRAPS))

    assert list(MODEL_KINDS) == list(MODEL_NAMES) == list(PICTURE_MODELS)
    assert '<option value="" selected>Automatic</option>' in form
    assert "Drawings: WD ViT Tagger v3" in form and "Photos: DINOv2 small" in form


def test_not_possible_shows_the_reason_and_nothing_else(edition: Edition) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["2 GB of memory at least", "no models"])

    page = page_of(edition)

    assert "Not possible on this computer: 2 GB of memory at least; no models." in page
    assert "<form" not in page.split("<main>")[1]
    assert "tagging.js" not in page


# Choosing the category


def test_the_list_offers_every_category_in_their_order_and_shows_the_first(edition: Edition) -> None:
    page = page_of(edition)

    names = [settings.category.name for settings in edition.settings.categories()]
    assert names[-2:] == [SCRAPS.name, SKETCHBOOK.name]  # after those the server starts with
    picker = re.search(r'<form method="get" action="/admin/tagging" class="category-picker.*?</form>', page, re.DOTALL)
    assert picker is not None
    assert re.findall(r"<option(?: selected)?>([^<]+)</option>", picker[0]) == names
    assert f"<option selected>{names[0]}</option>" in picker[0]
    assert f'<input type="hidden" name="category" value="{names[0]}">' in category_form(page)


def test_a_chosen_category_is_shown_alone(edition: Edition) -> None:
    edition.settings.change_category(SKETCHBOOK, "learning", None, ["general:wip"], [])

    page = page_of(edition, SKETCHBOOK)

    assert f"<option selected>{SKETCHBOOK.name}</option>" in page
    form = category_form(page)
    assert f'<input type="hidden" name="category" value="{SKETCHBOOK.name}">' in form
    assert 'value="learning" checked' in form
    assert re.search(r'<textarea name="skip"[^>]*>general:wip</textarea>', form)
    assert page.count('id="category"') == 1


def test_a_category_that_is_gone_is_not_found(edition: Edition) -> None:
    response = edition.browser.get("/admin/tagging", params={"category": "no-such-category"})

    assert response.status_code == 404
    assert "There is no category category:no-such-category." in response.text


def test_a_server_without_categories_links_to_the_namespace(edition: Edition) -> None:
    state = edition.browser.app.state
    for settings in edition.settings.categories():
        state.tag_admin.delete_tag(settings.category, None)

    page = page_of(edition)

    link = '<a href="/admin/namespaces/category/tags">category</a>'
    assert f"No categories yet: add values to the {link} namespace." in page
    assert "tagging.js" not in page


# Saving a category


def test_a_category_is_saved_with_one_term_per_line(edition: Edition) -> None:
    fields = {"mode": "learning", "model": "photos", "skip": "general:sketch\r\n\r\ngeneral:wip  \r\n",
              "never": "rating:*\ncharacter:*"}

    answer = save(edition, SCRAPS, **fields)

    assert answer.headers["location"] == f"/admin/tagging?category={SCRAPS.name}&saved=true"
    scraps = edition.settings.category(SCRAPS)
    assert (scraps.mode, scraps.model) == ("learning", "photos")
    assert (scraps.skip, scraps.never) == (["general:sketch", "general:wip"], ["character:*", "rating:*"])
    assert edition.settings.category(SKETCHBOOK).mode == "off"
    form = category_form(edition.browser.get(answer.headers["location"]).text)
    assert "Saved." in form
    assert re.search(r'<textarea name="skip"[^>]*>general:sketch\ngeneral:wip</textarea>', form)
    assert '<option value="photos" selected>' in form


def test_automatic_is_sent_as_an_empty_model(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", "photos", [], [])

    save(edition, SCRAPS, mode="learning", model="")

    assert edition.settings.category(SCRAPS).model is None


def test_a_wrong_term_names_its_line_changes_nothing_and_keeps_what_was_typed(edition: Edition) -> None:
    answer = save(edition, SCRAPS, mode="tagging", skip="general:sketch\n\nno such tag\n", never="")

    assert answer.status_code == 422
    form = category_form(answer.text)
    assert "Skip items with, line 3: One tag, e.g. general:draft" in form
    assert re.search(r'<textarea name="skip"[^>]*>general:sketch\n\nno such tag\n</textarea>', form)
    assert 'value="tagging" checked' in form
    assert f"<option selected>{SCRAPS.name}</option>" in answer.text
    assert edition.settings.category(SCRAPS).mode == "off"


def test_saving_a_category_that_is_gone_is_not_found(edition: Edition) -> None:
    answer = post(edition.browser, "/admin/tagging", category="no-such-category", mode="learning")

    assert answer.status_code == 404


def test_a_mode_other_than_off_is_refused_where_it_is_not_possible(edition: Edition) -> None:
    edition.hardware = HardwareCheck(Suitability.NOT_POSSIBLE, MACHINE, {}, ["no models"])

    answer = save(edition, SCRAPS, mode="learning")

    assert answer.status_code == 409
    assert edition.settings.category(SCRAPS).mode == "off"


# A category's Restore Defaults


def test_restoring_a_categorys_defaults_asks_first(edition: Edition) -> None:
    link = f'href="/admin/tagging/restore?category={SCRAPS.name}">Restore Defaults…</a>'
    assert link in category_form(page_of(edition, SCRAPS))

    page = edition.browser.get("/admin/tagging/restore", params={"category": SCRAPS.name}).text

    assert f"Restore the defaults of {SCRAPS.name}?" in page
    assert "<code>rating:*</code>" in page
    assert f'<input type="hidden" name="category" value="{SCRAPS.name}">' in page
    assert f'href="/admin/tagging?category={SCRAPS.name}">Cancel</a>' in page


def test_restoring_a_categorys_defaults_goes_back_to_it(edition: Edition) -> None:
    """What is restored and what stays: the settings' own tests."""
    edition.settings.change_category(SCRAPS, "tagging", "photos", ["general:sketch"], [])

    answer = post(edition.browser, "/admin/tagging/restore", category=SCRAPS.name)

    assert answer.headers["location"] == f"/admin/tagging?category={SCRAPS.name}&saved=true"
    assert edition.settings.category(SCRAPS).skip == []


def test_restoring_the_defaults_of_a_category_that_is_gone_is_not_found(edition: Edition) -> None:
    assert edition.browser.get("/admin/tagging/restore", params={"category": "gone"}).status_code == 404
    assert post(edition.browser, "/admin/tagging/restore", category="gone").status_code == 404


# What the tagger did


def test_progress_follows_the_mode_the_switch_and_the_tagger(edition: Edition) -> None:
    settings = edition.settings
    assert progress_of(page_of(edition, SCRAPS)) == ""  # off

    settings.change_category(SCRAPS, "learning", None, [], [])
    assert progress_of(page_of(edition, SCRAPS)) == "Waiting for the tagger"

    edition.tagger.states[SCRAPS] = CategoryState(pictures=20_647, unread=8_247)
    assert progress_of(page_of(edition, SCRAPS)) == "Analysing 12,400 of 20,647 items"

    tags = {"general:house": ready(127), "general:tree": TagResult(80, 0.71, 0.5, ready=False), "a": ready(60)}
    edition.tagger.states[SCRAPS] = CategoryState(
        learned_at=1.0, pictures=20_647, tags=tags, additions={"general:house": 840, "a": 400}
    )
    assert progress_of(page_of(edition, SCRAPS)) == "2 of 3 tags ready · would add 1,240"

    settings.change_category(SCRAPS, "tagging", None, [], [])
    edition.tagger.tag_counts[SCRAPS] = {"general:house": 1_900, "a": 450}  # not what the last learning would add
    assert progress_of(page_of(edition, SCRAPS)) == "2 of 3 tags ready · added 2,350"

    settings.turn(False)
    assert progress_of(page_of(edition, SCRAPS)) == "Auto tagging is off"
    assert '<a href="/admin/settings?section=tagging">Auto tagging is off</a>' in page_of(edition, SCRAPS)


def test_the_last_results_stay_while_the_tagger_learns_again(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    tags = {"general:house": ready(127), "general:tree": TagResult(80, 0.71, 0.5, ready=False)}
    edition.tagger.states[SCRAPS] = CategoryState(pictures=100, tags=tags, additions={"general:house": 30})
    assert progress_of(page_of(edition, SCRAPS)) == "1 of 2 tags ready · would add 30"  # a setting was saved

    edition.tagger.states[SCRAPS] = CategoryState(pictures=100, unread=40, tags=tags, additions={"general:house": 30})
    assert progress_of(page_of(edition, SCRAPS)) == "Analysing 60 of 100 items · 1 of 2 tags ready · would add 30"


def test_a_learning_without_tags_is_shown(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    edition.tagger.states[SCRAPS] = CategoryState(learned_at=1.0, pictures=100)  # no tag has enough examples yet

    assert progress_of(page_of(edition, SCRAPS)) == "0 of 0 tags ready · would add 0"


def test_waiting_until_there_is_something_to_show(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    edition.tagger.states[SCRAPS] = CategoryState(pictures=100)  # all analysed, learning not done yet

    assert progress_of(page_of(edition, SCRAPS)) == "Waiting for the tagger"


def test_progress_is_the_chosen_categorys(edition: Edition) -> None:
    edition.settings.change_category(SKETCHBOOK, "learning", None, [], [])
    edition.tagger.states[SKETCHBOOK] = CategoryState(pictures=100, unread=40)

    assert progress_of(page_of(edition, SKETCHBOOK)) == "Analysing 60 of 100 items"
    assert progress_of(page_of(edition, SCRAPS)) == ""


def test_the_model_now_is_shown_under_automatic_only(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    edition.tagger.states[SCRAPS] = CategoryState(model="drawings")
    assert ">now: Drawings (WD ViT Tagger v3)</span>" in live_parts(page_of(edition, SCRAPS))["live-model-now"]

    edition.settings.change_category(SCRAPS, "learning", "photos", [], [])
    assert "now:" not in live_parts(page_of(edition, SCRAPS))["live-model-now"]


def test_the_progress_address_serves_the_pages_live_parts_alone(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    edition.tagger.states[SCRAPS] = CategoryState(model="photos", pictures=100, unread=40)
    page = page_of(edition, SCRAPS)
    address = f"/admin/tagging/progress?category={SCRAPS.name}"
    assert (
        f'<script src="/admin/static/tagging.js" data-progress-url="{address}"\n'
        f'        data-page-url="/admin/tagging?category={SCRAPS.name}" defer></script>'
    ) in page

    response = edition.browser.get(address)

    assert response.status_code == 200
    assert "<form" not in response.text
    assert set(live_parts(page)) == {"live-progress", "live-model-now", "live-tags"}
    fresh = live_parts(response.text)
    assert {part_id: fresh[part_id] for part_id in live_parts(page)} == live_parts(page)
    assert set(fresh) == {"live-computer", "live-progress", "live-model-now", "live-tags"}  # computer: not possible
    edition.tagger.states[SCRAPS] = CategoryState(model="photos", pictures=100, unread=10)
    assert "Analysing 90 of 100 items" in live_parts(edition.browser.get(address).text)["live-progress"]


def test_without_a_category_the_progress_address_serves_the_computer_alone(edition: Edition) -> None:
    assert set(live_parts(edition.browser.get("/admin/tagging/progress").text)) == {"live-computer"}
    assert edition.browser.get("/admin/tagging/progress", params={"category": "gone"}).status_code == 404


def test_the_progress_address_needs_a_login(edition: Edition) -> None:
    edition.browser.cookies.clear()

    response = edition.browser.get("/admin/tagging/progress", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login")


def test_a_refused_form_gives_the_script_the_pages_own_address(edition: Edition) -> None:
    response = save(edition, SCRAPS, mode="learning", skip="no such tag")

    assert response.status_code == 422
    assert f'data-page-url="/admin/tagging?category={SCRAPS.name}"' in response.text  # not the form's: no POST again


def test_the_script_is_served(edition: Edition) -> None:
    script = edition.browser.get("/admin/static/tagging.js")

    assert script.status_code == 200
    assert "data-live" in script.text and "category-picker" in script.text


# The tag list


def tag_rows(page: str) -> list[list[str]]:
    """Each row's cells, as text; the header first."""
    table = re.search(r'<div id="live-tags" data-live>(.*?)</div>', page, re.DOTALL)
    assert table is not None
    rows = re.findall(r"<tr>(.*?)</tr>", table[1], re.DOTALL)
    return [[re.sub(r"<[^>]+>", "", cell).strip() for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.DOTALL)]
            for row in rows]


def test_the_tag_list_shows_ready_tags_first_then_the_others_then_those_with_too_few_examples(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    tags = {
        "general:tree": TagResult(300, 0.712, 0.5, ready=False),  # more examples than a ready one
        "general:house": ready(127),
        "general:barn": ready(1_500),
    }
    too_few = {"character:hero": TooFewExamples(57, 3), "general:boat": TooFewExamples(59, 1)}
    additions = {"general:house": 840, "general:barn": 1_204}
    edition.tagger.states[SCRAPS] = CategoryState(
        learned_at=1.0, pictures=100, tags=tags, additions=additions, too_few=too_few
    )

    assert tag_rows(page_of(edition, SCRAPS)) == [
        ["Tag", "Examples", "Right", "Would add", ""],
        ["general:barn", "1,500", "93%", "1,204", "Ready"],
        ["general:house", "127", "93%", "840", "Ready"],
        ["general:tree", "300", "71%", "–", "Not accurate enough"],
        ["general:boat", "59", "–", "–", "1 more example"],
        ["character:hero", "57", "–", "–", "3 more examples"],
    ]


def test_the_tag_list_says_added_when_the_category_is_on_and_shows_nothing_when_off(edition: Edition) -> None:
    edition.tagger.states[SCRAPS] = CategoryState(learned_at=1.0, tags={"general:house": ready(127)})

    edition.settings.change_category(SCRAPS, "tagging", None, [], [])
    assert tag_rows(page_of(edition, SCRAPS))[0][3] == "Added"

    edition.settings.change_category(SCRAPS, "off", None, [], [])
    assert "<table" not in live_parts(page_of(edition, SCRAPS))["live-tags"]


def test_the_tag_list_of_a_category_that_is_on_counts_the_items_with_the_automatic_tag(edition: Edition) -> None:
    """Not what the last learning added: that is nothing, once every item has its tags."""
    edition.settings.change_category(SCRAPS, "tagging", None, [], [])
    unclear = TagResult(300, 0.712, 0.5, ready=False)
    edition.tagger.states[SCRAPS] = CategoryState(
        learned_at=1.0,
        tags={"general:house": ready(127), "general:barn": ready(90), "general:tree": unclear, "general:hill": unclear},
        additions={"general:house": 0, "general:barn": 2},
        too_few={"general:boat": TooFewExamples(59, 1)},
    )
    # Tags that were ready once keep what they were added to
    edition.tagger.tag_counts[SCRAPS] = {"general:house": 840, "general:tree": 12, "general:boat": 3}

    assert [(row[0], row[3]) for row in tag_rows(page_of(edition, SCRAPS))[1:]] == [
        ("general:house", "840"),
        ("general:barn", "0"),
        ("general:hill", "–"),
        ("general:tree", "12"),
        ("general:boat", "3"),
    ]


def test_without_tags_near_enough_examples_there_is_no_list(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "learning", None, [], [])
    edition.tagger.states[SCRAPS] = CategoryState(learned_at=1.0, pictures=100)

    assert "<table" not in live_parts(page_of(edition, SCRAPS))["live-tags"]


# Turning a category off


def test_turning_a_category_off_asks_first_if_it_has_automatic_tags(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "tagging", "photos", [], [])
    edition.tagger.automatic[SCRAPS] = 3

    answer = save(edition, SCRAPS, mode="off", model="photos", skip="general:sketch\ngeneral:wip", never="rating:*")

    assert answer.status_code == 200
    assert f"Turn {SCRAPS.name} off?" in answer.text
    assert "3 photos and videos have automatic tags." in answer.text
    assert '<form method="post" action="/admin/tagging">' in answer.text
    for name, value in (("category", SCRAPS.name), ("mode", "off"), ("model", "photos")):
        assert f'<input type="hidden" name="{name}" value="{value}">' in answer.text
    assert '<textarea name="skip" hidden>general:sketch\ngeneral:wip</textarea>' in answer.text
    assert 'name="automatic_tags" value="keep"' in answer.text
    assert 'name="automatic_tags" value="remove"' in answer.text
    assert f'href="/admin/tagging?category={SCRAPS.name}">Cancel</a>' in answer.text
    assert "Back to Tagging" in answer.text
    assert edition.settings.category(SCRAPS).mode == "tagging"  # nothing saved yet
    assert edition.tagger.removed == []


@pytest.mark.parametrize(("answer", "removed"), [("keep", []), ("remove", [SCRAPS])])
def test_the_answer_saves_the_category_and_keeps_or_removes_its_automatic_tags(
    edition: Edition, answer: str, removed: list[TagName]
) -> None:
    edition.settings.change_category(SCRAPS, "tagging", "photos", [], [])
    edition.tagger.automatic[SCRAPS] = 3

    response = save(edition, SCRAPS, mode="off", model="", skip="general:sketch", never="", automatic_tags=answer)

    assert response.headers["location"] == f"/admin/tagging?category={SCRAPS.name}&saved=true"
    scraps = edition.settings.category(SCRAPS)
    assert (scraps.mode, scraps.model, scraps.skip, scraps.never) == ("off", None, ["general:sketch"], [])
    assert edition.tagger.removed == removed


@pytest.mark.parametrize(
    ("stored_mode", "automatic", "mode"),
    [("tagging", 0, "off"), ("off", 3, "off"), ("tagging", 3, "learning")],
    ids=["no automatic tags", "off already", "not turned off"],
)
def test_no_question_unless_a_category_with_automatic_tags_is_turned_off(
    edition: Edition, stored_mode: str, automatic: int, mode: str
) -> None:
    edition.settings.change_category(SCRAPS, stored_mode, None, [], [])
    edition.tagger.automatic[SCRAPS] = automatic

    response = save(edition, SCRAPS, mode=mode)

    assert response.status_code == 303
    assert edition.settings.category(SCRAPS).mode == mode
    assert edition.tagger.removed == []


def test_removing_is_only_for_a_category_turned_off(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "off", None, [], [])
    edition.tagger.automatic[SCRAPS] = 3

    save(edition, SCRAPS, mode="off", automatic_tags="remove")
    save(edition, SCRAPS, mode="learning", automatic_tags="remove")

    assert edition.tagger.removed == []


def test_a_refused_answer_removes_nothing(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "tagging", None, [], [])
    edition.tagger.automatic[SCRAPS] = 3

    response = save(edition, SCRAPS, mode="off", skip="no such tag", automatic_tags="remove")

    assert response.status_code == 422
    assert "Skip items with, line 1" in response.text
    assert edition.settings.category(SCRAPS).mode == "tagging"
    assert edition.tagger.removed == []


def test_wrong_terms_are_refused_before_the_question(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "tagging", None, [], [])
    edition.tagger.automatic[SCRAPS] = 3

    response = save(edition, SCRAPS, mode="off", skip="general:sketch\nno such tag")

    assert response.status_code == 422
    assert "Skip items with, line 2" in response.text
    assert f"Turn {SCRAPS.name} off?" not in response.text
    assert edition.settings.category(SCRAPS).mode == "tagging"


def test_an_unknown_answer_is_refused(edition: Edition) -> None:
    edition.settings.change_category(SCRAPS, "tagging", None, [], [])

    response = save(edition, SCRAPS, mode="off", automatic_tags="maybe")

    assert response.status_code == 422
    assert edition.settings.category(SCRAPS).mode == "tagging"
