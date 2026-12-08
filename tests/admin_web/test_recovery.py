# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The Recovery tab: what users deleted in the app, with Undo."""

import json
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from photobook_db.admin_web.recovery import time_left
from photobook_db.db.models import Deletion
from photobook_db.services.auth import Role

from ..helpers import PASSWORD, jpeg_bytes
from .conftest import post

COLOURS = ("red", "green", "blue", "teal", "navy", "olive", "maroon", "purple")


def log_in_app(client: TestClient) -> dict[str, str]:
    """A user of the app who may delete, next to the admin's browser session"""
    client.app.state.auth.create_user("restricted_user", PASSWORD, Role.USER, may_delete_media=True)
    login = {"username": "restricted_user", "password": PASSWORD, "device_name": "t"}
    return {"Authorization": f"Bearer {client.post('/api/v1/auth/tokens', json=login).json()['token']}"}


@pytest.fixture
def app_user(admin_browser: TestClient) -> dict[str, str]:
    return log_in_app(admin_browser)


def upload(client: TestClient, headers: dict[str, str], colour: str) -> int:
    metadata = json.dumps({"original_filename": f"{colour}.jpg", "tags": ["album:trip"]})
    files = {"file": (f"{colour}.jpg", jpeg_bytes(colour, (8, 8)))}
    return client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata}).json()["id"]


def delete(client: TestClient, headers: dict[str, str], media_ids: list[int]) -> None:
    response = client.post("/api/v1/media/bulk-delete", json={"media_ids": media_ids}, headers=headers)
    assert response.status_code == 200


def deletion_ids(page: str) -> list[int]:
    return [int(found) for found in re.findall(r'href="/admin/recovery/(\d+)/undo"', page)]


def test_says_when_nothing_is_deleted(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/recovery").text

    assert '<a href="/admin/recovery" aria-current="page">Recovery</a>' in page
    assert "Nothing is deleted." in page


def test_lists_each_deletion_with_a_few_thumbnails(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    media_ids = [upload(admin_browser, app_user, colour) for colour in COLOURS]
    delete(admin_browser, app_user, media_ids)

    page = admin_browser.get("/admin/recovery").text

    assert page.count('<img src="/admin/recovery/media/') == 6 + 8  # the row's few, and each file in the list
    assert f'<img src="/admin/recovery/media/{media_ids[0]}/thumbnail"' in page
    assert "+2 more" in page
    assert "restricted_user" in page
    assert "6 days left" in page  # a moment after the deletion: not quite 7 any more
    assert "Show all 8 files" in page
    assert page.count('action="/admin/recovery/media/') == 8 and "maroon.jpg" in page


def test_a_single_file_needs_no_list(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    delete(admin_browser, app_user, [upload(admin_browser, app_user, "red")])

    page = admin_browser.get("/admin/recovery").text

    assert "Show all" not in page and 'action="/admin/recovery/media/' not in page


def test_the_first_to_go_is_on_top(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    delete(admin_browser, app_user, [upload(admin_browser, app_user, "red")])
    delete(admin_browser, app_user, [upload(admin_browser, app_user, "green"), upload(admin_browser, app_user, "blue")])
    oldest, newest = admin_browser.app.state.media.list_deletions()

    assert deletion_ids(admin_browser.get("/admin/recovery").text) == [oldest.id, newest.id]


def test_brings_back_one_file_and_leaves_the_rest(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    first, second = upload(admin_browser, app_user, "red"), upload(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [first, second])

    response = post(admin_browser, f"/admin/recovery/media/{first}/undo")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/recovery?undone=1")
    assert "1 photo or video is back." in admin_browser.get(response.headers["location"]).text
    assert admin_browser.get(f"/api/v1/media/{first}", headers=app_user).status_code == 200
    assert admin_browser.get(f"/api/v1/media/{second}", headers=app_user).status_code == 404
    assert post(admin_browser, f"/admin/recovery/media/{first}/undo").status_code == 404


def test_a_thumbnail_is_for_the_admin_and_deleted_media_only(
    admin_browser: TestClient, app_user: dict[str, str]
) -> None:
    kept, deleted = upload(admin_browser, app_user, "red"), upload(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [deleted])

    thumbnail = admin_browser.get(f"/admin/recovery/media/{deleted}/thumbnail")
    assert (thumbnail.status_code, thumbnail.headers["content-type"]) == (200, "image/webp")
    assert admin_browser.get(f"/admin/recovery/media/{kept}/thumbnail").status_code == 404
    assert admin_browser.get(f"/api/v1/media/{deleted}/thumbnail", headers=app_user).status_code == 404

    admin_browser.cookies.clear()  # logged out
    response = admin_browser.get(f"/admin/recovery/media/{deleted}/thumbnail", follow_redirects=False)
    assert response.status_code == 303


def test_a_missing_thumbnail_is_made_again(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    deleted = upload(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [deleted])
    sha256 = admin_browser.app.state.media.get_deleted_media(deleted).sha256
    admin_browser.app.state.previews.delete_thumbnails(sha256)

    thumbnail = admin_browser.get(f"/admin/recovery/media/{deleted}/thumbnail")

    assert (thumbnail.status_code, thumbnail.headers["content-type"]) == (200, "image/webp")


def test_undo_asks_first_then_brings_them_back(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    media_ids = [upload(admin_browser, app_user, colour) for colour in COLOURS[:3]]
    delete(admin_browser, app_user, media_ids)
    (deletion_id,) = deletion_ids(admin_browser.get("/admin/recovery").text)

    question = admin_browser.get(f"/admin/recovery/{deletion_id}/undo").text
    assert "Bring back 3 photos and videos?" in question
    assert "restricted_user deleted" in question
    response = post(admin_browser, f"/admin/recovery/{deletion_id}/undo")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/recovery?undone=3")
    assert "3 photos and videos are back." in admin_browser.get(response.headers["location"]).text
    assert all(
        admin_browser.get(f"/api/v1/media/{media_id}", headers=app_user).status_code == 200 for media_id in media_ids
    )
    albums = admin_browser.get("/api/v1/albums", headers=app_user).json()["items"]
    assert [(album["name"], album["media_count"]) for album in albums] == [("trip", 3)]


def test_undo_needs_the_forms_token(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    delete(admin_browser, app_user, [upload(admin_browser, app_user, "red")])
    (deletion_id,) = deletion_ids(admin_browser.get("/admin/recovery").text)

    response = admin_browser.post(f"/admin/recovery/{deletion_id}/undo", data={}, follow_redirects=False)

    assert response.status_code == 403
    assert deletion_ids(admin_browser.get("/admin/recovery").text) == [deletion_id]


def test_undoing_twice_says_it_is_gone(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    delete(admin_browser, app_user, [upload(admin_browser, app_user, "red")])
    (deletion_id,) = deletion_ids(admin_browser.get("/admin/recovery").text)
    post(admin_browser, f"/admin/recovery/{deletion_id}/undo")

    response = post(admin_browser, f"/admin/recovery/{deletion_id}/undo")

    assert response.status_code == 404
    assert "undone already" in response.text
    assert admin_browser.get(f"/admin/recovery/{deletion_id}/undo").status_code == 404


@pytest.mark.parametrize(
    "after, text",
    [
        (timedelta(0), "7 days left"),
        (timedelta(days=5, hours=1), "1 day left"),
        (timedelta(days=6, hours=4, minutes=30), "19 hours left"),
        (timedelta(days=6, hours=23), "1 hour left"),
        (timedelta(days=6, hours=23, minutes=30), "less than an hour left"),
        (timedelta(days=7), "being deleted for good"),  # the cleanup has not come yet
        (timedelta(days=8), "being deleted for good"),
    ],
)
def test_says_how_much_time_is_left(
    admin_browser: TestClient, app_user: dict[str, str], after: timedelta, text: str
) -> None:
    delete(admin_browser, app_user, [upload(admin_browser, app_user, "red")])
    (deletion,) = admin_browser.app.state.media.list_deletions()

    assert time_left(deletion, deletion.created_at + after) == text


def test_an_expired_deletion_waits_for_the_cleanup(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    first, second = upload(admin_browser, app_user, "red"), upload(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [first, second])
    (deletion,) = admin_browser.app.state.media.list_deletions()
    with admin_browser.app.state.database.session() as session:
        week_earlier = deletion.created_at - timedelta(days=7)
        session.execute(update(Deletion).where(Deletion.id == deletion.id).values(created_at=week_earlier))
        session.commit()

    page = admin_browser.get("/admin/recovery").text

    assert "being deleted for good" in page
    assert deletion_ids(page) == [] and "Bring Back" not in page
    assert post(admin_browser, f"/admin/recovery/{deletion.id}/undo").status_code == 404
    assert post(admin_browser, f"/admin/recovery/media/{first}/undo").status_code == 404
