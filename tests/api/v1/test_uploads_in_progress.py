# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from typing import Any

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.importer import UploadProgress

from ...helpers import jpeg_bytes


def upload(client: TestClient, headers: dict[str, str], content: bytes) -> int:
    return client.post(
        "/api/v1/media",
        headers=headers,
        files={"file": ("part-name.jpg", content, "application/octet-stream")},
        data={"metadata": '{"original_filename": "beach.jpg"}'},
    ).status_code


def test_an_upload_is_listed_while_it_is_stored(
    client: TestClient, user_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    importer = client.app.state.importer
    seen: list[UploadProgress] = []
    import_media = importer.import_media

    def import_and_look(*arguments: Any) -> object:
        seen.extend(client.app.state.uploads_in_progress.current())
        return import_media(*arguments)

    monkeypatch.setattr(importer, "import_media", import_and_look)
    content = jpeg_bytes()

    assert upload(client, user_headers, content) == 201

    [listed] = seen
    user_id = client.app.state.auth.list_users()[0].id
    assert (listed.user_id, listed.file_name, listed.received_bytes, listed.storing) == (
        user_id, "beach.jpg", len(content), True  # the name the metadata gives
    )
    assert client.app.state.uploads_in_progress.current() == []


def test_a_refused_upload_is_no_longer_listed(client: TestClient, user_headers: dict[str, str]) -> None:
    assert upload(client, user_headers, b"not an image") == 415

    assert client.app.state.uploads_in_progress.current() == []
