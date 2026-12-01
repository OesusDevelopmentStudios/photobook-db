# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Deleting through the API: only with the delete permission. How deleted items are hidden is in
test_deleted_media.py; restricted items in test_restrictions.py."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import select, update

from photobook_db.db.models import Deletion
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import AuthService, Role
from photobook_db.services.importer import UploadMetadata
from photobook_db.utils.time import utc_now

from ...helpers import PASSWORD, jpeg_bytes

COLOURS = ("red", "green", "blue")


def log_in(client: TestClient, username: str, role: Role = Role.USER, may_delete: bool = False) -> dict[str, str]:
    client.app.state.auth.create_user(username, PASSWORD, role, may_delete_media=may_delete)
    login = {"username": username, "password": PASSWORD, "device_name": "t"}
    return {"Authorization": f"Bearer {client.post('/api/v1/auth/tokens', json=login).json()['token']}"}


@pytest.fixture
def deleter(client: TestClient) -> dict[str, str]:
    return log_in(client, "restricted_user", may_delete=True)


@pytest.fixture
def media_ids(client: TestClient, deleter: dict[str, str]) -> list[int]:
    ids = []
    for colour in COLOURS:
        metadata = json.dumps({"original_filename": f"{colour}.jpg"})
        files = {"file": (f"{colour}.jpg", jpeg_bytes(colour, (8, 8)))}
        ids.append(client.post("/api/v1/media", headers=deleter, files=files, data={"metadata": metadata}).json()["id"])
    return ids


def exists(client: TestClient, headers: dict[str, str], media_id: int) -> bool:
    return client.get(f"/api/v1/media/{media_id}", headers=headers).status_code == 200


def deletions(client: TestClient) -> list[int]:
    with client.app.state.database.session() as session:
        return [row.media_count for row in session.scalars(select(Deletion).order_by(Deletion.id))]


def is_refused(response: Response) -> bool:
    return response.status_code == 403 and response.json()["code"] == "delete_not_allowed"


def test_deletes_one(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    response = client.delete(f"/api/v1/media/{media_ids[0]}", headers=deleter)

    assert response.status_code == 204
    assert not exists(client, deleter, media_ids[0])
    assert exists(client, deleter, media_ids[1])
    assert deletions(client) == [1]


def test_deletes_many_as_one_deletion(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    body = {"media_ids": [media_ids[0], media_ids[2], media_ids[0]]}

    response = client.post("/api/v1/media/bulk-delete", json=body, headers=deleter)

    assert (response.status_code, response.json()) == (200, {"deleted": 2})
    assert [exists(client, deleter, media_id) for media_id in media_ids] == [False, True, False]
    assert deletions(client) == [2]


def test_one_unknown_id_deletes_nothing(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    response = client.post("/api/v1/media/bulk-delete", json={"media_ids": [*media_ids, 999]}, headers=deleter)

    assert response.status_code == 404
    assert all(exists(client, deleter, media_id) for media_id in media_ids)
    assert deletions(client) == []


@pytest.mark.parametrize("ids", [[], list(range(1, 1002))], ids=["none", "1001"])
def test_bulk_takes_1_to_1000_items(client: TestClient, deleter: dict[str, str], ids: list[int]) -> None:
    assert client.post("/api/v1/media/bulk-delete", json={"media_ids": ids}, headers=deleter).status_code == 422


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
def test_without_the_permission_nothing_is_deleted(
    client: TestClient, media_ids: list[int], deleter: dict[str, str], role: Role
) -> None:
    """Not the admin either, and not the uploader: deleter uploaded these, but no one else may delete them."""
    headers = log_in(client, "someone", role)

    assert is_refused(client.delete(f"/api/v1/media/{media_ids[0]}", headers=headers))
    assert is_refused(client.post("/api/v1/media/bulk-delete", json={"media_ids": media_ids}, headers=headers))
    assert all(exists(client, deleter, media_id) for media_id in media_ids)


def test_a_permission_taken_back_applies_at_once(
    client: TestClient, auth: AuthService, deleter: dict[str, str], media_ids: list[int]
) -> None:
    user = next(user for user in auth.list_users() if user.username == "restricted_user")

    auth.update_user(user.id, may_delete_media=False)

    assert is_refused(client.delete(f"/api/v1/media/{media_ids[0]}", headers=deleter))


def test_without_a_login_it_is_refused(client: TestClient, media_ids: list[int]) -> None:
    assert client.delete(f"/api/v1/media/{media_ids[0]}").status_code == 401


def upload_again(client: TestClient, headers: dict[str, str], colour: str, tags: list[str]) -> Response:
    metadata = json.dumps({"original_filename": f"again_{colour}.jpg", "tags": tags})
    files = {"file": ("again.jpg", jpeg_bytes(colour, (8, 8)))}
    return client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata})


def test_an_upload_of_a_deleted_file_brings_it_back(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    client.post("/api/v1/media/bulk-delete", json={"media_ids": media_ids[:2]}, headers=deleter)

    response = upload_again(client, deleter, COLOURS[0], ["beach"])

    assert (response.status_code, response.json()["id"]) == (201, media_ids[0])
    assert "general:beach" in response.json()["tags"]
    assert response.json()["original_filename"] == "red.jpg"  # it is the item as it was
    assert not exists(client, deleter, media_ids[1])  # the rest of that deletion stays deleted
    assert deletions(client) == [1]


def test_a_refused_tag_leaves_it_deleted(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    client.app.state.access.set_restricted_terms(user.id, ["rating:private"])
    client.delete(f"/api/v1/media/{media_ids[0]}", headers=deleter)

    response = upload_again(client, deleter, COLOURS[0], ["rating:private"])

    assert (response.status_code, response.json()["code"]) == (403, "tag_restricted")
    assert not exists(client, deleter, media_ids[0])


def test_what_the_user_could_not_see_stays_deleted(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    client.patch(f"/api/v1/media/{media_ids[0]}", json={"add_tags": ["rating:private"]}, headers=deleter)
    client.delete(f"/api/v1/media/{media_ids[0]}", headers=deleter)
    restricted = log_in(client, "someone")
    someone = next(user for user in client.app.state.auth.list_users() if user.username == "someone")
    client.app.state.access.set_restricted_terms(someone.id, ["rating:private"])

    response = upload_again(client, restricted, COLOURS[0], [])

    assert (response.status_code, response.json()["code"]) == (409, "duplicate_media")
    assert "existing_media_id" not in response.json()
    assert not exists(client, deleter, media_ids[0])


def test_an_expired_deletion_is_not_brought_back_halfway(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    client.delete(f"/api/v1/media/{media_ids[0]}", headers=deleter)
    with client.app.state.database.session() as session:
        session.execute(update(Deletion).values(created_at=utc_now() - timedelta(days=8)))
        session.commit()

    response = upload_again(client, deleter, COLOURS[0], [])

    assert (response.status_code, response.json()["code"]) == (409, "media_being_deleted")
    assert not exists(client, deleter, media_ids[0])


def test_a_folder_import_brings_it_back_too(
    client: TestClient, deleter: dict[str, str], media_ids: list[int], tmp_path: Path
) -> None:
    client.delete(f"/api/v1/media/{media_ids[0]}", headers=deleter)
    source = tmp_path / "import" / "red.jpg"
    source.parent.mkdir()
    source.write_bytes(jpeg_bytes(COLOURS[0], (8, 8)))

    record = client.app.state.importer.import_copy(source, UploadMetadata("red.jpg"), None, Restrictions([]))

    assert record.id == media_ids[0]
    assert exists(client, deleter, media_ids[0])
