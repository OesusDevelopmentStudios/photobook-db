# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Uploads refused for the file itself are kept as warnings for the admins."""

import json

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db.services.importer import ImportFailureInfo

from ...helpers import jpeg_bytes


def upload(client: TestClient, headers: dict[str, str], content: bytes, metadata: dict[str, object]) -> Response:
    """The file part is named differently from original_filename, to show which name is kept."""
    return client.post(
        "/api/v1/media",
        headers=headers,
        files={"file": ("part-name.jpg", content, "application/octet-stream")},
        data={"metadata": json.dumps(metadata)},
    )


def failures(client: TestClient) -> list[ImportFailureInfo]:
    return client.app.state.import_failures.list_failures()


def user_id(client: TestClient, username: str) -> int:
    return next(user.id for user in client.app.state.auth.list_users() if user.username == username)


def test_a_file_that_is_not_an_image_is_kept(client: TestClient, user_headers: dict[str, str]) -> None:
    response = upload(client, user_headers, b"not an image", {"original_filename": "notes.jpg"})

    assert response.status_code == 415
    [failure] = failures(client)
    assert (failure.user_id, failure.file_name, failure.code, failure.title, failure.detail) == (
        user_id(client, "restricted_user"),
        "notes.jpg",
        "unsupported_media_type",
        response.json()["title"],
        response.json()["detail"],
    )


@pytest.mark.parametrize("size_bytes", [2000, 1024 * 1024], ids=["found while receiving", "announced"])
def test_a_file_too_large_is_kept_under_its_part_name(
    client: TestClient, user_headers: dict[str, str], size_bytes: int
) -> None:
    """Refused before the metadata is read: the file part's name is all there is."""
    client.app.state.settings.set("max_image_upload_bytes", 1000)
    client.app.state.settings.set("max_video_upload_bytes", 1000)

    response = upload(client, user_headers, b"x" * size_bytes, {"original_filename": "dunes.jpg"})

    assert response.status_code == 413
    assert [(failure.file_name, failure.code) for failure in failures(client)] == [("part-name.jpg", "file_too_large")]


def test_a_refusal_after_receiving_keeps_the_original_file_name(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    client.app.state.settings.set("max_image_upload_bytes", 100)  # a JPEG of 40×30 is larger, a video may be

    response = upload(client, user_headers, jpeg_bytes(), {"original_filename": "dunes.jpg"})

    assert response.status_code == 413
    assert [failure.file_name for failure in failures(client)] == ["dunes.jpg"]


@pytest.mark.parametrize(
    ("metadata", "code"),
    [
        ({"original_filename": "a.jpg", "tags": ["a|b"]}, "invalid_tag"),
        ({"original_filename": "a.jpg", "client_sha256": "0" * 64}, "checksum_mismatch"),
        ({"tags": ["summer"]}, "validation_error"),
    ],
    ids=["invalid tag", "damaged on the way", "invalid metadata"],
)
def test_problems_of_the_request_are_not_kept(
    client: TestClient, user_headers: dict[str, str], metadata: dict[str, object], code: str
) -> None:
    response = upload(client, user_headers, jpeg_bytes(), metadata)

    assert response.json()["code"] == code
    assert failures(client) == []


def test_uploads_taken_and_duplicates_are_not_kept(client: TestClient, user_headers: dict[str, str]) -> None:
    assert upload(client, user_headers, jpeg_bytes(), {"original_filename": "beach.jpg"}).status_code == 201

    response = upload(client, user_headers, jpeg_bytes(), {"original_filename": "beach.jpg"})

    assert response.json()["code"] == "duplicate_media"
    assert failures(client) == []
