# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db.services.server_settings import ServerSettings, SettingsChanges

from .conftest import csrf_token_in

MIB = 1024 * 1024


def save(browser: TestClient, section: str, **fields: str) -> Response:
    """Sends a section's form with the given fields."""
    form = {"csrf_token": csrf_token_in(browser.get(f"/admin/settings?section={section}").text)} | fields
    return browser.post(f"/admin/settings/{section}", data=form, follow_redirects=False)


def save_limits(browser: TestClient, image_mib: str = "200", video_mib: str = "4096") -> Response:
    return save(browser, "uploads", max_image_upload_mib=image_mib, max_video_upload_mib=video_mib)


def server_settings(browser: TestClient) -> ServerSettings:
    return browser.app.state.server_settings


def sidebar(page: str) -> list[tuple[str, bool]]:
    """(name, current) of each section in the sidebar."""
    nav = page.split('<nav class="settings-sidebar"')[1].split("</nav>")[0]
    links = re.findall(r'<a href="[^"]*"( aria-current="page")?>([^<]*)</a>', nav)
    return [(name, current != "") for current, name in links]


FORMS = {
    "general": 'action="/admin/settings/accent"',
    "uploads": 'action="/admin/settings/uploads"',
    "library": 'action="/admin/settings/library"',
    "updates": 'action="/admin/settings/updates"',
    "server": 'id="server-helper"',  # no host helper here; test_server_management has the rest
}


@pytest.mark.parametrize("section", FORMS)
def test_each_section_shows_its_own_form(admin_browser: TestClient, section: str) -> None:
    page = admin_browser.get(f"/admin/settings?section={section}").text

    names = {"general": "General", "uploads": "Uploads", "library": "Library", "updates": "Updates", "server": "Server"}
    assert sidebar(page) == [(name, key == section) for key, name in names.items()]
    assert f"<h2>{names[section]}</h2>" in page
    assert [key for key, form in FORMS.items() if form in page] == [section]


def test_opens_on_general(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/settings").text

    assert ("General", True) in sidebar(page)
    assert FORMS["general"] in page


def test_an_unknown_section_is_a_404_page(admin_browser: TestClient) -> None:
    response = admin_browser.get("/admin/settings?section=nowhere")

    assert response.status_code == 404
    assert "There are no such settings." in response.text


def test_uploads_shows_the_limits(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/settings?section=uploads").text

    assert re.search(r'name="max_image_upload_mib"[^>]*value="200"', page)
    assert re.search(r'name="max_video_upload_mib"[^>]*value="4096"[^>]*\s+min="1" max="65536"', page)


def test_library_shows_the_path_template_and_the_folder(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/settings?section=library").text

    assert 'value="{category}/{author}/{year}"' in page
    assert str(server_settings(admin_browser).current().library_dir) in page
    assert 'name="rating_values"' not in page  # managed on the rating namespace's page
    assert '<a href="/admin/namespaces/rating/tags">rating</a>' in page
    assert "Import folder" not in page


def test_saves_the_upload_limit(admin_browser: TestClient) -> None:
    response = save_limits(admin_browser, image_mib="50")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/settings?section=uploads&saved=true")
    assert server_settings(admin_browser).current().max_image_upload_bytes == 50 * MIB
    assert admin_browser.app.state.jobs.list_jobs() == []
    page = admin_browser.get(response.headers["location"]).text
    assert "Saved." in page
    assert ("Uploads", True) in sidebar(page)


def test_saves_the_video_upload_limit(admin_browser: TestClient) -> None:
    response = save_limits(admin_browser, video_mib="8192")

    assert response.status_code == 303
    current = server_settings(admin_browser).current()
    assert (current.max_image_upload_bytes, current.max_video_upload_bytes) == (200 * MIB, 8192 * MIB)


def test_a_new_path_template_starts_a_relayout_job(admin_browser: TestClient) -> None:
    response = save(admin_browser, "library", path_template="{category}/{year}")

    [job] = admin_browser.app.state.jobs.list_jobs()
    assert job.kind == "relayout"
    assert response.headers["location"] == f"/admin/settings?section=library&saved=true&relayout_job={job.id}"
    page = admin_browser.get(response.headers["location"]).text
    assert f'<a href="/admin/jobs/{job.id}">Job {job.id}</a> now moves the files' in page
    assert server_settings(admin_browser).current().path_template == "{category}/{year}"


def test_the_same_path_template_starts_no_job(admin_browser: TestClient) -> None:
    response = save(admin_browser, "library", path_template="{category}/{author}/{year}")

    assert response.headers["location"] == "/admin/settings?section=library&saved=true"
    assert admin_browser.app.state.jobs.list_jobs() == []


def test_unchanged_limits_keep_their_exact_bytes(admin_browser: TestClient) -> None:
    exact = SettingsChanges(max_image_upload_bytes=50 * MIB + 123, max_video_upload_bytes=5000 * MIB + 456)
    server_settings(admin_browser).change(exact, user_id=None)

    save_limits(admin_browser, image_mib="50", video_mib="5000")

    current = server_settings(admin_browser).current()
    assert (current.max_image_upload_bytes, current.max_video_upload_bytes) == (50 * MIB + 123, 5000 * MIB + 456)


def test_an_invalid_path_template_is_shown_in_its_form_and_not_saved(admin_browser: TestClient) -> None:
    response = save(admin_browser, "library", path_template="{category}/{nonsense}")

    assert response.status_code == 422
    assert "Path template: Unknown placeholder {nonsense}" in response.text
    assert 'value="{category}/{nonsense}"' in response.text
    assert ("Library", True) in sidebar(response.text)
    assert server_settings(admin_browser).current().path_template == "{category}/{author}/{year}"


def test_problems_without_a_field_are_shown_too(admin_browser: TestClient) -> None:
    response = save_limits(admin_browser, image_mib="0")

    assert response.status_code == 422
    assert "Invalid upload limit. The image upload limit must be from" in response.text


def test_a_refused_video_limit_stays_in_the_form(admin_browser: TestClient) -> None:
    response = save_limits(admin_browser, video_mib="70000")

    assert response.status_code == 422
    assert "Invalid upload limit. The video upload limit must be from" in response.text
    assert re.search(r'name="max_video_upload_mib"[^>]*value="70000"', response.text)
    assert ("Uploads", True) in sidebar(response.text)
    assert server_settings(admin_browser).current().max_video_upload_bytes == 4096 * MIB


def choose_accent(browser: TestClient, **fields: str) -> Response:
    form = {"csrf_token": csrf_token_in(browser.get("/admin/settings").text)} | fields
    return browser.post("/admin/settings/accent", data=form, follow_redirects=False)


def pressed_swatches(page: str) -> list[str]:
    return re.findall(r'class="swatch" name="accent_color" value="(#[0-9a-f]{6})"[^>]*aria-pressed="true"', page)


def test_pages_use_the_plasma_blue_at_first(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/settings").text

    assert "--accent: #3daee9;" in page
    assert pressed_swatches(page) == ["#3daee9"]


def test_a_swatch_changes_the_accent_colour(admin_browser: TestClient) -> None:
    response = choose_accent(admin_browser, accent_color="#e93a9a")

    assert response.headers["location"] == "/admin/settings?section=general&saved=true"
    assert server_settings(admin_browser).web_accent_color() == "#e93a9a"
    assert "--accent: #e93a9a;" in admin_browser.get("/admin").text


def test_a_custom_accent_colour_is_shown_as_such(admin_browser: TestClient) -> None:
    choose_accent(admin_browser, accent_color="custom", custom_color="#123456")

    page = admin_browser.get("/admin/settings").text
    assert server_settings(admin_browser).web_accent_color() == "#123456"
    assert "In use: <code>#123456</code>" in page
    assert pressed_swatches(page) == []


def test_an_invalid_colour_is_refused(admin_browser: TestClient) -> None:
    response = choose_accent(admin_browser, accent_color="custom", custom_color="blue")

    assert response.status_code == 422
    assert "Web accent color: A colour as #rrggbb" in response.text
    assert ("General", True) in sidebar(response.text)
    assert server_settings(admin_browser).web_accent_color() == "#3daee9"


def search_index(page: str) -> list[tuple[str, str, str, str]]:
    """(section, id, label, keywords) of each setting the search knows."""
    index = page.split('<ul class="settings-index" hidden>')[1].split("</ul>")[0]
    return re.findall(
        r'<a href="/admin/settings\?section=(\w+)#([\w-]+)" data-section="[^"]*"\s+data-keywords="([^"]*)">([^<]*)</a>',
        index,
    )


@pytest.mark.parametrize("section", FORMS)
def test_every_setting_can_be_searched_for(admin_browser: TestClient, section: str) -> None:
    page = admin_browser.get(f"/admin/settings?section={section}").text

    on_the_page = re.findall(r'class="(?:[\w-]+ )?setting" id="([\w-]+)"', page)
    indexed = search_index(page)
    assert on_the_page, "the section shows no setting"
    assert on_the_page == [setting_id for key, setting_id, _keywords, _label in indexed if key == section]
    for _key, setting_id, keywords, label in indexed:
        assert label.strip() and len(keywords.split()) >= 3, setting_id


def test_the_search_shows_only_with_its_script(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/settings").text

    assert '<script src="/admin/static/settings-search.js" defer></script>' in page
    assert re.search(r'<input type="search" class="settings-search"[^>]*\shidden>', page)
    assert '<div class="settings-results" role="list" aria-label="Matching settings" hidden>' in page
    script = admin_browser.get("/admin/static/settings-search.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]


def test_only_the_settings_page_has_a_script(admin_browser: TestClient) -> None:
    """Every other page works without JavaScript."""
    for path in ("/admin", "/admin/users", "/admin/namespaces", "/admin/recovery"):
        assert "<script" not in admin_browser.get(path).text, path
