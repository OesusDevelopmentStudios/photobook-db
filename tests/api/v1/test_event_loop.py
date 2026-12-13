# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The database and the files are used from the thread pool, never on the event loop, which every request shares."""

import asyncio
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from ...helpers import upload_jpeg


def on_the_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False

    return True


def watch(monkeypatch: pytest.MonkeyPatch, service: object, names: list[str]) -> list[str]:
    """The names of the watched methods called on the event loop."""
    on_loop: list[str] = []
    for name in names:
        method: Callable[..., object] = getattr(service, name)

        def watched(*args: object, _method: Callable[..., object] = method, _name: str = name) -> object:
            if on_the_event_loop():
                on_loop.append(_name)
            return _method(*args)

        monkeypatch.setattr(service, name, watched)
    return on_loop


def test_an_upload_waits_off_the_event_loop(
    client: TestClient, user_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    on_loop = watch(
        monkeypatch, client.app.state.importer, ["new_incoming_path", "largest_upload_bytes", "import_media"]
    )

    upload_jpeg(client, user_headers, "red")

    assert on_loop == []


def test_a_tag_change_waits_off_the_event_loop(
    client: TestClient, user_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    media_id = upload_jpeg(client, user_headers, "red")
    on_loop = watch(monkeypatch, client.app.state.media, ["change_tags_of_many", "get_media_list"])

    response = client.post(
        "/api/v1/media/bulk-tags", headers=user_headers, json={"media_ids": [media_id], "add_tags": ["beach"]}
    )

    assert response.status_code == 200, response.text
    assert on_loop == []
