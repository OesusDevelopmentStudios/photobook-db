# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Settings → Updates, and the notice of a newer photobook-db in the top bar."""

import re

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db.services.updates import FetchFailed, Release, UpdateCheck

from .conftest import post

UPDATES = "/admin/settings?section=updates"


def github_says(browser: TestClient, tag: str | None, current: str = "0.3.1", checked: bool = True) -> None:
    """A check whose answer is the given release, or a failure; this server is `current`. With checked=False, the
    answer waits for the next check."""

    def fetch() -> Release:
        if tag is None:
            raise FetchFailed("GitHub could not be reached: timed out")

        return Release(tag, f"https://github.com/example/releases/tag/{tag}")

    updates = UpdateCheck(browser.app.state.settings, current, fetch)
    browser.app.state.updates.stop()
    browser.app.state.updates = updates
    if checked:
        updates.check_now()


def save(browser: TestClient, **fields: str) -> Response:
    return post(browser, "/admin/settings/updates", **fields)


def check_now(browser: TestClient) -> Response:
    """Presses the page's button."""
    assert re.search(r'<form method="post" action="/admin/settings/updates/check">', browser.get(UPDATES).text)
    return post(browser, "/admin/settings/updates/check")


def notice(page: str) -> str | None:
    found = re.search(r'<a class="update-notice"[^>]*>(.*?)</a>', page, re.DOTALL)
    return None if found is None else re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", found.group(1))).strip()


def section_text(page: str) -> str:
    content = page.split('<div class="setting" id="last-update-check">')[1].split("</dl>")[0]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", content)).strip()


def test_the_check_is_on_at_first(admin_browser: TestClient) -> None:
    page = admin_browser.get(UPDATES).text

    assert re.search(r'name="update_check" value="true" checked>', page)
    assert "Not yet: the first is a minute after the server starts." in page


def test_turns_the_check_off_and_on(admin_browser: TestClient) -> None:
    response = save(admin_browser)  # an unticked box is not sent

    assert (response.status_code, response.headers["location"]) == (303, f"{UPDATES}&saved=true")
    assert admin_browser.app.state.updates.enabled() is False
    page = admin_browser.get(response.headers["location"]).text
    assert "Saved." in page and not re.search(r'name="update_check" value="true" checked>', page)

    save(admin_browser, update_check="true")

    assert admin_browser.app.state.updates.enabled() is True


def test_shows_an_up_to_date_server(admin_browser: TestClient) -> None:
    github_says(admin_browser, "v0.3.1")

    page = admin_browser.get(UPDATES).text

    up_to_date = r"This server 0\.3\.1 Last check \S+ \S+ UTC Latest release 0\.3\.1 · this server is up to date\."
    assert re.fullmatch(up_to_date, section_text(page))
    assert notice(page) is None


def test_a_newer_release_is_noticed_on_every_page(admin_browser: TestClient) -> None:
    github_says(admin_browser, "v0.3.2")

    for path in ("/admin", "/admin/users", "/admin/recovery", UPDATES):
        assert notice(admin_browser.get(path).text) == "photobook-db 0.3.2 is available", path

    page = admin_browser.get(UPDATES).text
    assert 'href="/admin/settings?section=updates#last-update-check"' in page
    assert '<a href="https://github.com/example/releases/tag/v0.3.2">0.3.2</a>' in page
    assert "· newer than this server." in section_text(page)
    assert "new 0.x line" not in page


def test_a_new_line_says_the_apps_need_updating_too(admin_browser: TestClient) -> None:
    github_says(admin_browser, "v0.4.0")

    page = admin_browser.get(UPDATES).text

    assert "It starts a new 0.x line: the app's users need its new version too" in section_text(page)


def test_a_failed_check_says_why(admin_browser: TestClient) -> None:
    github_says(admin_browser, None)

    text = section_text(admin_browser.get(UPDATES).text)

    assert "failed: GitHub could not be reached: timed out It is tried again a day later." in text
    assert "Latest release" not in text


def test_with_the_check_off_only_the_updates_page_shows_the_last_result(admin_browser: TestClient) -> None:
    github_says(admin_browser, "v0.3.2")

    save(admin_browser)

    page = admin_browser.get(UPDATES).text
    assert notice(page) is None
    assert "Latest release 0.3.2 · newer than this server." in section_text(page)
    assert admin_browser.get("/api/v1/server/info").json()["update"] is None


@pytest.mark.parametrize("daily_check", [True, False])
def test_checks_at_once_when_asked(admin_browser: TestClient, daily_check: bool) -> None:
    github_says(admin_browser, "v0.3.2", checked=False)
    admin_browser.app.state.updates.set_enabled(daily_check)

    response = check_now(admin_browser)

    assert (response.status_code, response.headers["location"]) == (303, f"{UPDATES}#last-update-check")
    page = admin_browser.get(UPDATES).text
    assert "Latest release 0.3.2 · newer than this server." in section_text(page)
    assert notice(page) == ("photobook-db 0.3.2 is available" if daily_check else None)
    assert admin_browser.app.state.updates.enabled() is daily_check


def test_a_failed_check_while_the_daily_one_is_off_promises_no_other(admin_browser: TestClient) -> None:
    github_says(admin_browser, None, checked=False)
    admin_browser.app.state.updates.set_enabled(False)

    check_now(admin_browser)

    text = section_text(admin_browser.get(UPDATES).text)
    assert text.endswith("failed: GitHub could not be reached: timed out")


@pytest.mark.parametrize("path", ["/admin/login", "/admin/setup"])
def test_pages_before_the_login_show_no_notice(client: TestClient, path: str) -> None:
    github_says(client, "v0.3.2")

    assert notice(client.get(path).text) is None
