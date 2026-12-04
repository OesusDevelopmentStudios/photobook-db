# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The overview's warnings: uploads refused for the file itself."""

import re

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.auth import Role
from photobook_db.services.importer import ImportFailures, file_too_large
from photobook_db.utils.problems import Problem

from ..helpers import PASSWORD
from .conftest import post

UNSUPPORTED = Problem(415, "unsupported_media_type", "Not a supported image", "The image data is damaged.")


def failures(browser: TestClient) -> ImportFailures:
    return browser.app.state.import_failures


def uploader(browser: TestClient, username: str = "sample_user") -> int:
    return browser.app.state.auth.create_user(username, PASSWORD, Role.USER).id


def warning_rows(page: str) -> list[str]:
    """Each row's cells as text, without the tags."""
    table = page.split("<h2>Warnings</h2>")[1].split("</table>")[0]
    rows = re.findall(r"<tr>(.*?)</tr>", table, re.DOTALL)[1:]  # without the header
    return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row)).strip() for row in rows]


def test_without_warnings_there_is_no_section(admin_browser: TestClient) -> None:
    assert "<h2>Warnings</h2>" not in admin_browser.get("/admin").text


def test_lists_the_warnings_newest_first(admin_browser: TestClient) -> None:
    user_id = uploader(admin_browser)
    failures(admin_browser).record(user_id, "notes.jpg", UNSUPPORTED)
    failures(admin_browser).record(user_id, "waves.mp4", file_too_large(1000, "videos"))

    page = admin_browser.get("/admin").text

    when = r"\d{4}-\d\d-\d\d \d\d:\d\d UTC"
    first, second = warning_rows(page)
    too_large = "File too large The server accepts videos of at most 1000 bytes."
    assert re.fullmatch(f"{when} sample_user waves.mp4 {too_large} Dismiss", first)
    damaged = "Not a supported image The image data is damaged."
    assert re.fullmatch(f"{when} sample_user notes.jpg {damaged} Dismiss", second)
    assert page.index("<h2>Running jobs</h2>") < page.index("<h2>Warnings</h2>") < page.index("<h2>Finished jobs</h2>")
    assert "Each is forgotten 30 days later." in page


def test_a_warning_without_a_name_or_user(admin_browser: TestClient) -> None:
    user_id = uploader(admin_browser)
    failures(admin_browser).record(user_id, "", UNSUPPORTED)
    admin_browser.app.state.auth.delete_user(user_id)

    [row] = warning_rows(admin_browser.get("/admin").text)

    assert row.endswith("a removed user no name given Not a supported image The image data is damaged. Dismiss")


def test_dismisses_one(admin_browser: TestClient) -> None:
    user_id = uploader(admin_browser)
    failures(admin_browser).record(user_id, "notes.jpg", UNSUPPORTED)
    failures(admin_browser).record(user_id, "dunes.jpg", UNSUPPORTED)
    notes = failures(admin_browser).list_failures()[-1]

    response = post(admin_browser, f"/admin/warnings/{notes.id}/dismiss")

    assert (response.status_code, response.headers["location"]) == (303, "/admin")
    assert [failure.file_name for failure in failures(admin_browser).list_failures()] == ["dunes.jpg"]
    assert post(admin_browser, f"/admin/warnings/{notes.id}/dismiss").status_code == 303  # gone already: no error


def test_dismisses_all(admin_browser: TestClient) -> None:
    user_id = uploader(admin_browser)
    for name in ("notes.jpg", "dunes.jpg"):
        failures(admin_browser).record(user_id, name, UNSUPPORTED)
    assert 'action="/admin/warnings/dismiss-all"' in admin_browser.get("/admin").text

    response = post(admin_browser, "/admin/warnings/dismiss-all")

    assert (response.status_code, response.headers["location"]) == (303, "/admin")
    assert failures(admin_browser).list_failures() == []


@pytest.mark.parametrize("path", ["/admin/warnings/1/dismiss", "/admin/warnings/dismiss-all"])
def test_dismissing_needs_the_forms_token(admin_browser: TestClient, path: str) -> None:
    failures(admin_browser).record(uploader(admin_browser), "notes.jpg", UNSUPPORTED)

    response = admin_browser.post(path, data={"csrf_token": "0" * 64})

    assert response.status_code == 403
    assert len(failures(admin_browser).list_failures()) == 1
