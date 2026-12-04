# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Uploads on the overview, while the server receives and stores them."""

import re

from fastapi.testclient import TestClient

from photobook_db.services.auth import Role

from ..helpers import PASSWORD

REFRESH = '<meta http-equiv="refresh" content="2">'


def running_section(page: str) -> str:
    return page.split("<h2>Running</h2>")[1].split("<h2>")[0]


def upload_rows(page: str) -> list[str]:
    """Each row's cells as text, without the tags."""
    table = running_section(page).split('<table class="uploads">')[1].split("</table>")[0]
    rows = re.findall(r"<tr>(.*?)</tr>", table, re.DOTALL)[1:]  # without the header
    return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row)).strip() for row in rows]


def test_lists_the_uploads_and_reloads_meanwhile(admin_browser: TestClient) -> None:
    user_id = admin_browser.app.state.auth.create_user("sample_user", PASSWORD, Role.USER).id
    uploads = admin_browser.app.state.uploads_in_progress

    with uploads.track(user_id) as arriving, uploads.track(user_id) as storing, uploads.track(user_id):
        arriving.file_name, arriving.received_bytes = "waves.mp4", 3 * 1024 * 1024
        storing.file_name, storing.received_bytes, storing.storing = "beach.jpg", 2048, True
        page = admin_browser.get("/admin").text

    when = r"\d{4}-\d\d-\d\d \d\d:\d\d UTC"
    first, second, third = upload_rows(page)
    assert re.fullmatch(f"waves.mp4 Receiving 3.0 MiB {when} sample_user", first)
    assert re.fullmatch(f"beach.jpg Storing 2.0 KiB {when} sample_user", second)
    assert re.fullmatch(f"no name yet Receiving 0 Bytes {when} sample_user", third)
    assert "Nothing is running." not in page
    assert REFRESH in page
    assert REFRESH not in admin_browser.get("/admin").text  # all done


def test_without_uploads_or_jobs_nothing_is_running(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin").text

    assert "Nothing is running." in running_section(page)
    assert 'class="uploads"' not in page
