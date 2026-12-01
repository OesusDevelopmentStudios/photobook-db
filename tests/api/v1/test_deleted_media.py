# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A deleted media item is hidden on every route, from the admin too, as if it did not exist; nothing counts it. Only
an upload of its file brings it back. The admin uploads two photos, both in the album trip and tagged summer, and
deletes one of them."""

import json
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update

from photobook_db.db.models import Media as MediaModel
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import Role

from ...helpers import PASSWORD, jpeg_bytes


@dataclass
class Setup:
    admin: dict[str, str]  # request headers
    user: dict[str, str]
    user_id: int
    kept_id: int
    deleted_id: int
    deleted_bytes: bytes


def upload(client: TestClient, headers: dict[str, str], content: bytes, tags: list[str]) -> Response:
    metadata = json.dumps({"original_filename": "a.jpg", "tags": tags})
    files = {"file": ("a.jpg", content)}
    return client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata})


def log_in(client: TestClient, username: str, role: Role) -> tuple[dict[str, str], int]:
    user = client.app.state.auth.create_user(username, PASSWORD, role)
    login = {"username": username, "password": PASSWORD, "device_name": "t"}
    return {"Authorization": f"Bearer {client.post('/api/v1/auth/tokens', json=login).json()['token']}"}, user.id


def make_video(client: TestClient, media_id: int) -> None:
    with client.app.state.database.session() as session:
        session.execute(
            update(MediaModel).where(MediaModel.id == media_id).values(media_kind="video", duration_ms=2000)
        )
        session.commit()


@pytest.fixture
def setup(client: TestClient) -> Setup:
    admin, admin_id = log_in(client, "admin_user", Role.ADMIN)
    user, user_id = log_in(client, "restricted_user", Role.USER)
    deleted_bytes = jpeg_bytes("red", (8, 8))
    # The deleted one first: in the album, it would be the cover.
    deleted_tags = ["album:trip", "album:gone", "summer", "only_deleted"]
    deleted_id = upload(client, admin, deleted_bytes, deleted_tags).json()["id"]
    kept_id = upload(client, admin, jpeg_bytes("green", (8, 8)), ["album:trip", "summer"]).json()["id"]
    client.app.state.media.delete_media([deleted_id], admin_id, Restrictions([]))
    return Setup(admin, user, user_id, kept_id, deleted_id, deleted_bytes)


def everyone(setup: Setup) -> list[dict[str, str]]:
    return [setup.admin, setup.user]


def expect_not_found(method: str, path: str) -> Callable[[TestClient, Setup], None]:
    def check(client: TestClient, setup: Setup) -> None:
        body = {"add_tags": ["beach"]} if method == "PATCH" else {"degrees": 90} if method == "POST" else None
        for headers in everyone(setup):
            response = client.request(method, path.format(media_id=setup.deleted_id), json=body, headers=headers)
            assert response.status_code == 404

    return check


def expect_video_not_found(path: str, method: str = "GET") -> Callable[[TestClient, Setup], None]:
    """For a route only videos have: both items are made videos, so the kept one shows the route works."""

    def check(client: TestClient, setup: Setup) -> None:
        make_video(client, setup.deleted_id)
        make_video(client, setup.kept_id)
        for headers in everyone(setup):
            assert client.request(method, path.format(media_id=setup.kept_id), headers=headers).status_code != 404
            assert client.request(method, path.format(media_id=setup.deleted_id), headers=headers).status_code == 404

    return check


def check_search_leaves_it_out(client: TestClient, setup: Setup) -> None:
    for headers in everyone(setup):
        body = client.get("/api/v1/media", params={"q": "summer", "include_hidden": True}, headers=headers).json()
        assert ([item["id"] for item in body["items"]], body["total"]) == ([setup.kept_id], 1)


def check_upload_brings_it_back(client: TestClient, setup: Setup) -> None:
    """Its file uploaded again: as if Undo had brought it back, with the upload's tags too."""
    response = upload(client, setup.user, setup.deleted_bytes, ["beach"])
    assert (response.status_code, response.json()["id"]) == (201, setup.deleted_id)
    assert {"general:beach", "general:summer", "album:trip"} <= set(response.json()["tags"])
    assert client.get(f"/api/v1/media/{setup.deleted_id}", headers=setup.admin).status_code == 200


def check_bulk_refuses(client: TestClient, setup: Setup) -> None:
    body = {"media_ids": [setup.kept_id, setup.deleted_id], "add_tags": ["beach"]}
    assert client.post("/api/v1/media/bulk-tags", json=body, headers=setup.admin).status_code == 404
    assert "general:beach" not in client.get(f"/api/v1/media/{setup.kept_id}", headers=setup.admin).json()["tags"]


def check_delete_refuses(client: TestClient, setup: Setup) -> None:
    """With the permission, so that the answer is about the item, not the user."""
    client.app.state.auth.update_user(setup.user_id, may_delete_media=True)
    assert client.delete(f"/api/v1/media/{setup.deleted_id}", headers=setup.user).status_code == 404


def check_bulk_delete_refuses(client: TestClient, setup: Setup) -> None:
    client.app.state.auth.update_user(setup.user_id, may_delete_media=True)
    body = {"media_ids": [setup.kept_id, setup.deleted_id]}
    assert client.post("/api/v1/media/bulk-delete", json=body, headers=setup.user).status_code == 404
    assert client.get(f"/api/v1/media/{setup.kept_id}", headers=setup.user).status_code == 200  # all or nothing


def check_tag_counts_leave_it_out(client: TestClient, setup: Setup) -> None:
    expect_not_found("GET", "/api/v1/media/{media_id}/tag-counts")(client, setup)
    counts = client.get(f"/api/v1/media/{setup.kept_id}/tag-counts", headers=setup.admin).json()["items"]
    assert {item["tag"]: item["media_count"] for item in counts}["general:summer"] == 1


def check_suggestions_do_not_count_it(client: TestClient, setup: Setup) -> None:
    items = client.get("/api/v1/tags", params={"prefix": "general:"}, headers=setup.admin).json()["items"]
    assert {item["tag"]: item["media_count"] for item in items} == {"general:summer": 1, "general:only_deleted": 0}


def check_albums_leave_it_out(client: TestClient, setup: Setup) -> None:
    for headers in everyone(setup):
        response = client.get("/api/v1/albums", params={"include_hidden": True}, headers=headers)
        albums = [(album["name"], album["media_count"], album["cover"]["id"]) for album in response.json()["items"]]
        assert albums == [("trip", 1, setup.kept_id)]


def check_album_move_refuses(client: TestClient, setup: Setup) -> None:
    move = "/api/v1/albums/trip/order"
    for body in ({"media_ids": [setup.deleted_id], "before_media_id": None},
                 {"media_ids": [setup.kept_id], "before_media_id": setup.deleted_id}):
        assert client.post(move, json=body, headers=setup.admin).status_code == 404


def check_album_rename(client: TestClient, setup: Setup) -> None:
    """An album of a deleted item only is gone; another one takes it along, so Undo finds it in the renamed album."""
    rename = {"name": "journey"}
    assert client.post("/api/v1/albums/gone/rename", json=rename, headers=setup.admin).status_code == 404
    assert client.post("/api/v1/albums/trip/rename", json=rename, headers=setup.admin).status_code == 200
    assert "album:journey" in [str(tag) for tag in client.app.state.media.get_media(setup.deleted_id).tags]


# Every route that reads or changes media, and how it must treat a deleted item. A new media route must be added here;
# test_every_media_route_is_checked fails until it is.
DELETED_RULES = {
    ("GET", "/api/v1/media"): check_search_leaves_it_out,
    ("POST", "/api/v1/media"): check_upload_brings_it_back,
    ("POST", "/api/v1/media/bulk-tags"): check_bulk_refuses,
    ("POST", "/api/v1/media/bulk-delete"): check_bulk_delete_refuses,
    ("DELETE", "/api/v1/media/{media_id}"): check_delete_refuses,
    ("GET", "/api/v1/media/{media_id}"): expect_not_found("GET", "/api/v1/media/{media_id}"),
    ("GET", "/api/v1/media/{media_id}/tag-counts"): check_tag_counts_leave_it_out,
    ("PATCH", "/api/v1/media/{media_id}"): expect_not_found("PATCH", "/api/v1/media/{media_id}"),
    ("GET", "/api/v1/media/{media_id}/file"): expect_not_found("GET", "/api/v1/media/{media_id}/file"),
    ("GET", "/api/v1/media/{media_id}/thumbnail"): expect_not_found("GET", "/api/v1/media/{media_id}/thumbnail"),
    ("GET", "/api/v1/media/{media_id}/storyboard"): expect_video_not_found("/api/v1/media/{media_id}/storyboard"),
    ("GET", "/api/v1/media/{media_id}/storyboard/sprite"): expect_video_not_found(
        "/api/v1/media/{media_id}/storyboard/sprite"
    ),
    ("POST", "/api/v1/media/{media_id}/stream"): expect_video_not_found("/api/v1/media/{media_id}/stream", "POST"),
    ("POST", "/api/v1/media/{media_id}/rotation"): expect_not_found("POST", "/api/v1/media/{media_id}/rotation"),
    ("GET", "/api/v1/tags"): check_suggestions_do_not_count_it,
    ("GET", "/api/v1/albums"): check_albums_leave_it_out,
    ("POST", "/api/v1/albums/{name}/order"): check_album_move_refuses,
    ("POST", "/api/v1/albums/{name}/rename"): check_album_rename,
}


@pytest.mark.parametrize("route", list(DELETED_RULES), ids=[f"{method} {path}" for method, path in DELETED_RULES])
def test_deleted_item_is_hidden_on_every_route(client: TestClient, setup: Setup, route: tuple[str, str]) -> None:
    DELETED_RULES[route](client, setup)


def test_every_media_route_is_checked(client: TestClient) -> None:
    """Reads the routes from the API schema, which lists every REST route the app serves."""
    media_routes = {
        (method.upper(), path)
        for path, operations in client.app.openapi()["paths"].items()
        if path.startswith(("/api/v1/media", "/api/v1/tags", "/api/v1/albums"))
        for method in operations
    }

    assert media_routes == set(DELETED_RULES), "Add the new media route to DELETED_RULES with its expected behaviour."


def test_a_stream_url_from_before_stops_working(client: TestClient) -> None:
    admin, admin_id = log_in(client, "admin_user", Role.ADMIN)
    video_id = upload(client, admin, jpeg_bytes("blue", (8, 8)), []).json()["id"]
    make_video(client, video_id)
    url = client.post(f"/api/v1/media/{video_id}/stream", headers=admin).json()["url"]
    assert client.get(url).status_code == 200

    client.app.state.media.delete_media([video_id], admin_id, Restrictions([]))

    assert client.get(url).status_code == 404
