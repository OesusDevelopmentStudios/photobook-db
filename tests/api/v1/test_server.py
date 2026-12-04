# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import contextlib
import io
import json
import sys
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import photobook_db
from photobook_db.config import Config
from photobook_db.services.auth import Role
from photobook_db.services.video_probe import VideoProbe
from photobook_db.services.same_machine import app_specific_id

from ...helpers import PASSWORD

MACHINE_ID = "0123456789abcdef0123456789abcdef"
HOST_LIBRARY = Path("/home/restricted_user/Pictures/photobook-library")


@pytest.fixture
def config(config: Config) -> Config:
    """The server's computer has a machine ID; the library is mounted into a container from HOST_LIBRARY."""
    config.host_machine_id_file.write_text(MACHINE_ID + "\n")
    return replace(config, host_library_dir=HOST_LIBRARY)


def test_server_info_is_public_and_names_the_server(client: TestClient) -> None:
    response = client.get("/api/v1/server/info")

    assert response.status_code == 200
    assert response.json() == {
        "name": "photobook-db",
        "version": photobook_db.__version__,
        "api_version": 1,
        "setup_required": True,
        "video_support": client.app.state.video_probe.available(),
        "update": None,  # nothing checked yet
    }


def test_says_whether_it_takes_videos(client: TestClient) -> None:
    client.app.state.video_probe = VideoProbe(ffprobe="no-such-ffprobe", ffmpeg="no-such-ffmpeg")

    assert client.get("/api/v1/server/info").json()["video_support"] is False

    client.app.state.video_probe = VideoProbe(ffprobe=sys.executable, ffmpeg=sys.executable)  # both found

    assert client.get("/api/v1/server/info").json()["video_support"] is True


def test_setup_is_no_longer_required_once_an_admin_exists(client: TestClient) -> None:
    client.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN)

    response = client.get("/api/v1/server/info")

    assert response.json()["setup_required"] is False


def test_gives_a_client_on_the_same_computer_the_library_folder(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    response = client.get("/api/v1/server/local", params={"machine": app_specific_id(MACHINE_ID)}, headers=user_headers)

    assert response.status_code == 200
    assert response.json() == {"library_dir": str(HOST_LIBRARY)}


def test_refuses_a_client_on_another_computer(client: TestClient, user_headers: dict[str, str]) -> None:
    other_computer = app_specific_id("fedcba9876543210fedcba9876543210")

    response = client.get("/api/v1/server/local", params={"machine": other_computer}, headers=user_headers)

    assert response.status_code == 404
    assert response.json()["code"] == "not_same_machine"


def github_answers(monkeypatch: pytest.MonkeyPatch, tag: str) -> None:
    release = json.dumps({"tag_name": tag, "html_url": f"https://github.com/example/releases/tag/{tag}"}).encode()
    answer = contextlib.nullcontext(io.BytesIO(release))
    monkeypatch.setattr(urllib.request, "urlopen", lambda _request, timeout: answer)


def test_server_info_names_a_newer_release(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    github_answers(monkeypatch, "v99.0.0")

    client.app.state.updates.check_now()

    assert client.get("/api/v1/server/info").json()["update"] == {
        "version": "99.0.0", "same_line": False, "url": "https://github.com/example/releases/tag/v99.0.0"
    }


def test_server_info_names_no_release_while_the_check_is_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    github_answers(monkeypatch, "v99.0.0")
    client.app.state.updates.check_now()

    client.app.state.settings.set("update_check", False)

    assert client.get("/api/v1/server/info").json()["update"] is None
