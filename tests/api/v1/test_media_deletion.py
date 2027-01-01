# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Deleting through the API: only with the delete permission. How deleted items are hidden is in
test_deleted_media.py; restricted items in test_restrictions.py."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import func, select, update

from photobook_db.db.models import Deletion, MediaItem
from photobook_db.services.auth import AuthService, Role
from photobook_db.services.tags import TagName
from photobook_db.utils.time import utc_now

from ...helpers import change_tags, delete_item, delete_media, jpeg_bytes, link_media, restrict
from .conftest import log_in

COLOURS = ("red", "green", "blue")


@pytest.fixture
def deleter(client: TestClient) -> dict[str, str]:
    return log_in(client, "restricted_user", may_delete_media=True)


@pytest.fixture
def media_ids(client: TestClient, deleter: dict[str, str]) -> list[int]:
    ids = []
    for colour in COLOURS:
        metadata = json.dumps({"original_filename": f"{colour}.jpg"})
        files = {"file": (f"{colour}.jpg", jpeg_bytes(colour, (8, 8)))}
        ids.append(client.post("/api/v1/media", headers=deleter, files=files, data={"metadata": metadata}).json()["id"])
    return ids


def exists(client: TestClient, headers: dict[str, str], media_id: int) -> bool:
    return client.get(f"/api/v1/items/{media_id}", headers=headers).status_code == 200


def deletions(client: TestClient) -> list[int]:
    """How many of each deletion's media are still deleted"""
    query = (
        select(func.count(MediaItem.id))
        .select_from(Deletion)
        .outerjoin(MediaItem, MediaItem.deletion_id == Deletion.id)
        .group_by(Deletion.id)
        .order_by(Deletion.id)
    )
    with client.app.state.database.session() as session:
        return list(session.scalars(query))


def is_refused(response: Response) -> bool:
    return response.status_code == 403 and response.json()["code"] == "delete_not_allowed"


def test_deletes_one(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    response = delete_media(client, deleter, media_ids[0])

    assert (response.status_code, response.json()) == (200, {"deleted": 1})
    assert not exists(client, deleter, media_ids[0])
    assert exists(client, deleter, media_ids[1])
    assert deletions(client) == [1]


def test_deletes_many_as_one_deletion(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    response = delete_media(client, deleter, media_ids[0], media_ids[2], media_ids[0])

    assert (response.status_code, response.json()) == (200, {"deleted": 2})
    assert [exists(client, deleter, media_id) for media_id in media_ids] == [False, True, False]
    assert deletions(client) == [2]


def test_a_media_goes_with_all_its_variants(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    link_media(client, deleter, *media_ids[:2])

    response = delete_media(client, deleter, media_ids[0])

    assert (response.status_code, response.json()) == (200, {"deleted": 2})
    assert [exists(client, deleter, media_id) for media_id in media_ids] == [False, False, True]
    assert deletions(client) == [2]


def test_one_variant_goes_alone(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    link_media(client, deleter, *media_ids[:2])

    response = delete_item(client, deleter, media_ids[0])

    assert (response.status_code, response.content) == (204, b"")
    assert [exists(client, deleter, media_id) for media_id in media_ids] == [False, True, True]
    assert delete_item(client, deleter, media_ids[0]).status_code == 404


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
def test_without_the_permission_nothing_is_deleted(
    client: TestClient, media_ids: list[int], deleter: dict[str, str], role: Role
) -> None:
    """Not the admin either, and not the uploader: deleter uploaded these, but no one else may delete them."""
    headers = log_in(client, "someone", role)

    assert is_refused(delete_media(client, headers, media_ids[0]))
    assert is_refused(delete_media(client, headers, *media_ids))
    assert is_refused(delete_item(client, headers, media_ids[0]))
    assert all(exists(client, deleter, media_id) for media_id in media_ids)


def test_a_permission_taken_back_applies_at_once(
    client: TestClient, auth: AuthService, deleter: dict[str, str], media_ids: list[int]
) -> None:
    user = next(user for user in auth.list_users() if user.username == "restricted_user")

    auth.update_user(user.id, may_delete_media=False)

    assert is_refused(delete_media(client, deleter, media_ids[0]))


def upload_again(client: TestClient, headers: dict[str, str], colour: str, tags: list[str]) -> Response:
    metadata = json.dumps({"original_filename": f"again_{colour}.jpg", "tags": tags})
    files = {"file": ("again.jpg", jpeg_bytes(colour, (8, 8)))}
    return client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata})


def test_an_upload_of_a_deleted_file_brings_it_back(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    delete_media(client, deleter, *media_ids[:2])

    response = upload_again(client, deleter, COLOURS[0], ["beach"])

    assert (response.status_code, response.json()["id"]) == (201, media_ids[0])
    assert "general:beach" in response.json()["tags"]
    assert response.json()["original_filename"] == "red.jpg"  # it is the item as it was
    assert not exists(client, deleter, media_ids[1])  # the rest of that deletion stays deleted
    assert deletions(client) == [1]


def test_a_refused_tag_leaves_it_deleted(client: TestClient, deleter: dict[str, str], media_ids: list[int]) -> None:
    user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    restrict(client.app.state, user.id, ["rating:private"])
    delete_media(client, deleter, media_ids[0])

    response = upload_again(client, deleter, COLOURS[0], ["rating:private"])

    assert (response.status_code, response.json()["code"]) == (422, "invalid_tag")
    assert not exists(client, deleter, media_ids[0])


def imply(client: TestClient, tag: str, implied: str) -> None:
    tag_admin = client.app.state.tag_admin
    tag_admin.create_tag(tag)
    tag_admin.add_implication(TagName("general", tag), implied, None)


# Also what a tag implies: the check and the tags are one change with the undo
def test_a_refused_implied_tag_leaves_it_deleted(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    restrict(client.app.state, user.id, ["rating:private"])
    imply(client, "diary", "rating:private")
    delete_media(client, deleter, media_ids[0])

    response = upload_again(client, deleter, COLOURS[0], ["diary"])

    assert (response.status_code, response.json()["code"]) == (422, "invalid_tag")
    assert not exists(client, deleter, media_ids[0])


def test_conflicting_implied_tags_leave_it_deleted(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    imply(client, "diary", "rating:private")
    imply(client, "poster", "rating:public")
    delete_media(client, deleter, media_ids[0])

    response = upload_again(client, deleter, COLOURS[0], ["diary", "poster"])

    assert (response.status_code, response.json()["code"]) == (422, "implication_conflict")
    assert not exists(client, deleter, media_ids[0])


def test_what_the_user_could_not_see_stays_deleted(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    change_tags(client, deleter, media_ids[0], ["rating:private"])
    delete_media(client, deleter, media_ids[0])
    restricted = log_in(client, "someone")
    someone = next(user for user in client.app.state.auth.list_users() if user.username == "someone")
    restrict(client.app.state, someone.id, ["rating:private"])

    response = upload_again(client, restricted, COLOURS[0], [])

    assert (response.status_code, response.json()["code"]) == (409, "duplicate_media")
    assert "existing_item_id" not in response.json()
    assert not exists(client, deleter, media_ids[0])


def test_an_expired_deletion_is_not_brought_back_halfway(
    client: TestClient, deleter: dict[str, str], media_ids: list[int]
) -> None:
    delete_media(client, deleter, media_ids[0])
    with client.app.state.database.session() as session:
        session.execute(update(Deletion).values(created_at=utc_now() - timedelta(days=8)))
        session.commit()

    response = upload_again(client, deleter, COLOURS[0], [])

    assert (response.status_code, response.json()["code"]) == (409, "media_being_deleted")
    assert not exists(client, deleter, media_ids[0])
