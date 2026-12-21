# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.media import KindSize

from .test_updates import github_says


def text_of(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page.split("<main>")[1]))


def test_counts_photos_and_videos_apart_with_their_size(
    admin_browser: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes = {"image": KindSize(44_301, 120_160_000_000), "video": KindSize(424, 27_616_000_000)}
    monkeypatch.setattr(admin_browser.app.state.media, "library_size", lambda: sizes)

    text = text_of(admin_browser.get("/admin").text)

    assert "Photos 44,301 (120.2 GB) Videos 424 (27.6 GB) Users 1" in text


def test_describes_the_server(admin_browser: TestClient) -> None:
    text = text_of(admin_browser.get("/admin").text)

    assert "· standard edition" in text
    assert "Address http://testserver" in text
    assert re.search(r"Running since \d{4}-\d\d-\d\d \d\d:\d\d UTC", text)
    assert re.search(r"Disk [\d.]+ .B free of [\d.]+ .B", text)


def test_says_whether_the_server_is_up_to_date(admin_browser: TestClient) -> None:
    def updates() -> str:
        return text_of(admin_browser.get("/admin").text).split("Updates ")[1].split(" Address")[0]

    assert updates() == "Not checked yet"
    github_says(admin_browser, "v0.3.1")
    assert updates() == "Up to date"
    github_says(admin_browser, "v0.3.2")
    assert updates() == "0.3.2 is available"
    github_says(admin_browser, None)
    assert updates() == "The last check failed"
    admin_browser.app.state.updates.set_enabled(False)
    assert updates() == "Not checked"
