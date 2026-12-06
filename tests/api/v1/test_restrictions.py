# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What a user with restricted tags can see and do. An admin uploads a public and a private image; the user
"restricted_user" is restricted from rating:private."""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update

from photobook_db.config import Config
from photobook_db.db.models import Media as MediaModel
from photobook_db.services.auth import Role

from ...helpers import PASSWORD, jpeg_bytes


@dataclass
class Setup:
    admin: dict[str, str]  # request headers
    restricted_user: dict[str, str]
    restricted_user_id: int
    safe_id: int
    private_id: int
    private_bytes: bytes


def upload(client: TestClient, headers: dict[str, str], content: bytes, tags: list[str]) -> Response:
    metadata = json.dumps({"original_filename": "a.jpg", "tags": tags})
    files = {"file": ("a.jpg", content)}
    return client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata})


def log_in(client: TestClient, username: str, role: Role) -> tuple[dict[str, str], int]:
    user = client.app.state.auth.create_user(username, PASSWORD, role)
    login = {"username": username, "password": PASSWORD, "device_name": "t"}
    token = client.post("/api/v1/auth/tokens", json=login).json()["token"]
    return {"Authorization": f"Bearer {token}"}, user.id


@pytest.fixture
def setup(client: TestClient) -> Setup:
    admin, _admin_id = log_in(client, "admin_user", Role.ADMIN)
    restricted_user, restricted_user_id = log_in(client, "restricted_user", Role.USER)
    client.app.state.access.set_restricted_tags(restricted_user_id, ["rating:private"])
    private_bytes = jpeg_bytes("red", (8, 8))
    safe_id = upload(client, admin, jpeg_bytes("green", (8, 8)), ["rating:public", "summer"]).json()["id"]
    private_id = upload(client, admin, private_bytes, ["rating:private", "summer"]).json()["id"]
    return Setup(admin, restricted_user, restricted_user_id, safe_id, private_id, private_bytes)


def found(client: TestClient, headers: dict[str, str], params: dict[str, object]) -> tuple[set[int], str]:
    body = client.get("/api/v1/media", params=params, headers=headers).json()
    return {item["id"] for item in body["items"]}, body["effective_query"]


def tags_of(client: TestClient, setup: Setup, media_id: int) -> list[str]:
    return client.get(f"/api/v1/media/{media_id}", headers=setup.admin).json()["tags"]


@pytest.mark.parametrize(
    "params",
    [{}, {"q": "rating:private"}, {"q": "summer", "include_hidden": True}],
    ids=["everything", "searching for the restricted tag", "without hidden filters"],
)
def test_search_never_shows_restricted_media(client: TestClient, setup: Setup, params: dict[str, object]) -> None:
    images, effective_query = found(client, setup.restricted_user, params)

    assert setup.private_id not in images
    assert effective_query == params.get("q", "")  # restricted_user has no hidden filters; restrictions are never shown


def test_admin_sees_everything(client: TestClient, setup: Setup) -> None:
    assert found(client, setup.admin, {})[0] == {setup.safe_id, setup.private_id}


@pytest.mark.parametrize("suffix", ["", "/file", "/thumbnail"])
def test_restricted_item_does_not_exist_for_the_user(client: TestClient, setup: Setup, suffix: str) -> None:
    assert client.get(f"/api/v1/media/{setup.private_id}{suffix}", headers=setup.restricted_user).status_code == 404
    assert client.get(f"/api/v1/media/{setup.private_id}{suffix}", headers=setup.admin).status_code == 200
    assert client.get(f"/api/v1/media/{setup.safe_id}{suffix}", headers=setup.restricted_user).status_code == 200


def test_restricted_tags_are_never_suggested(client: TestClient, setup: Setup) -> None:
    def suggestions(headers: dict[str, str]) -> list[str]:
        response = client.get("/api/v1/tags", params={"prefix": "rating:"}, headers=headers)
        return [item["tag"] for item in response.json()["items"]]

    assert suggestions(setup.restricted_user) == ["rating:public"]
    assert set(suggestions(setup.admin)) == {"rating:private", "rating:public"}


def test_lifting_a_restriction_applies_at_once(client: TestClient, setup: Setup) -> None:
    client.app.state.access.set_restricted_tags(setup.restricted_user_id, [])

    assert setup.private_id in found(client, setup.restricted_user, {"include_hidden": True})[0]


def test_upload_with_a_restricted_tag_is_refused(client: TestClient, setup: Setup, config: Config) -> None:
    response = upload(client, setup.restricted_user, jpeg_bytes("blue", (8, 8)), ["rating:private"])

    assert (response.status_code, response.json()["code"]) == (422, "invalid_tag")
    assert response.json()["tag"] == "rating:private"
    assert "restrict" not in response.text  # as for a malformed tag: nothing says the tag is restricted
    assert os.listdir(config.library_dir / ".incoming") == []
    assert len(found(client, setup.admin, {})[0]) == 2  # only the two of the setup


def test_an_album_cannot_get_a_restricted_name(client: TestClient, setup: Setup) -> None:
    """Even when an album has that name already: album_exists would tell that it exists."""
    client.app.state.access.set_restricted_tags(setup.restricted_user_id, ["rating:private", "album:sweets"])
    client.patch(f"/api/v1/media/{setup.private_id}", json={"add_tags": ["album:sweets"]}, headers=setup.admin)
    client.patch(f"/api/v1/media/{setup.safe_id}", json={"add_tags": ["album:trip"]}, headers=setup.admin)

    response = client.post("/api/v1/albums/trip/rename", json={"name": "Sweets"}, headers=setup.restricted_user)

    assert (response.status_code, response.json()["code"], response.json()["title"]) == (
        422, "invalid_tag", "Invalid name"
    )
    assert "album:trip" in tags_of(client, setup, setup.safe_id)


def test_duplicate_of_a_restricted_item_does_not_say_which(client: TestClient, setup: Setup) -> None:
    response = upload(client, setup.restricted_user, setup.private_bytes, ["summer"])

    assert response.status_code == 409
    assert "existing_media_id" not in response.json()
    assert "sha256" in response.json()


def test_adding_a_restricted_tag_is_refused(client: TestClient, setup: Setup) -> None:
    response = client.patch(
        f"/api/v1/media/{setup.safe_id}", json={"add_tags": ["rating:private"]}, headers=setup.restricted_user
    )

    assert (response.status_code, response.json()["code"]) == (422, "invalid_tag")
    assert "rating:public" in tags_of(client, setup, setup.safe_id)


def test_restricted_item_cannot_be_tagged(client: TestClient, setup: Setup) -> None:
    response = client.patch(
        f"/api/v1/media/{setup.private_id}", json={"add_tags": ["beach"]}, headers=setup.restricted_user
    )

    assert response.status_code == 404
    assert "general:beach" not in tags_of(client, setup, setup.private_id)


def test_bulk_change_with_a_restricted_item_changes_nothing(client: TestClient, setup: Setup) -> None:
    body = {"media_ids": [setup.safe_id, setup.private_id], "add_tags": ["album:trip"]}

    response = client.post("/api/v1/media/bulk-tags", json=body, headers=setup.restricted_user)

    assert response.status_code == 404
    assert "album:trip" not in tags_of(client, setup, setup.safe_id)


def expect_not_found(method: str, path: str) -> Callable[[TestClient, Setup], None]:
    def check(client: TestClient, setup: Setup) -> None:
        body = {"add_tags": ["beach"]} if method == "PATCH" else {"degrees": 90} if method == "POST" else None
        response = client.request(
            method, path.format(media_id=setup.private_id), json=body, headers=setup.restricted_user
        )
        assert response.status_code == 404

    return check


def check_search_excludes(client: TestClient, setup: Setup) -> None:
    params = {"q": "summer", "include_hidden": True}
    assert setup.private_id not in found(client, setup.restricted_user, params)[0]
    assert client.get("/api/v1/media", params=params, headers=setup.restricted_user).json()["total"] == 1
    assert client.get("/api/v1/media", params=params, headers=setup.admin).json()["total"] == 2


def check_upload_refuses(client: TestClient, setup: Setup) -> None:
    assert upload(client, setup.restricted_user, jpeg_bytes("blue", (8, 8)), ["rating:private"]).status_code == 422
    duplicate = upload(client, setup.restricted_user, setup.private_bytes, [])
    assert duplicate.status_code == 409 and "existing_media_id" not in duplicate.json()


def check_bulk_refuses(client: TestClient, setup: Setup) -> None:
    body = {"media_ids": [setup.private_id], "add_tags": ["beach"]}
    assert client.post("/api/v1/media/bulk-tags", json=body, headers=setup.restricted_user).status_code == 404


def check_autocomplete_hides(client: TestClient, setup: Setup) -> None:
    response = client.get("/api/v1/tags", params={"prefix": "rating:"}, headers=setup.restricted_user)
    assert "rating:private" not in [item["tag"] for item in response.json()["items"]]


def check_albums_leave_it_out(client: TestClient, setup: Setup) -> None:
    for media_id in (setup.private_id, setup.safe_id):  # the private one first: for an admin, the cover
        client.patch(f"/api/v1/media/{media_id}", json={"add_tags": ["album:trip"]}, headers=setup.admin)

    response = client.get("/api/v1/albums", params={"include_hidden": True}, headers=setup.restricted_user)

    albums = [(album["name"], album["media_count"], album["cover"]["id"]) for album in response.json()["items"]]
    assert albums == [("trip", 1, setup.safe_id)]


def check_delete_refuses(client: TestClient, setup: Setup) -> None:
    """With the permission, so that the answer is about the item, not the user."""
    client.app.state.auth.update_user(setup.restricted_user_id, may_delete_media=True)
    assert client.delete(f"/api/v1/media/{setup.private_id}", headers=setup.restricted_user).status_code == 404
    assert client.get(f"/api/v1/media/{setup.private_id}", headers=setup.admin).status_code == 200


def check_bulk_delete_refuses(client: TestClient, setup: Setup) -> None:
    client.app.state.auth.update_user(setup.restricted_user_id, may_delete_media=True)
    body = {"media_ids": [setup.safe_id, setup.private_id]}
    assert client.post("/api/v1/media/bulk-delete", json=body, headers=setup.restricted_user).status_code == 404
    assert client.get(f"/api/v1/media/{setup.safe_id}", headers=setup.admin).status_code == 200  # all or nothing


def check_album_move_refuses(client: TestClient, setup: Setup) -> None:
    """A restricted item can neither move nor be moved before; the others still can."""
    for media_id in (setup.safe_id, setup.private_id):
        client.patch(f"/api/v1/media/{media_id}", json={"add_tags": ["album:trip"]}, headers=setup.admin)

    move = "/api/v1/albums/trip/order"
    for body in ({"media_ids": [setup.private_id], "before_media_id": None},
                 {"media_ids": [setup.safe_id], "before_media_id": setup.private_id}):
        assert client.post(move, json=body, headers=setup.restricted_user).status_code == 404

    body = {"media_ids": [setup.safe_id], "before_media_id": None}
    assert client.post(move, json=body, headers=setup.restricted_user).status_code == 204


def check_album_rename_needs_a_visible_item(client: TestClient, setup: Setup) -> None:
    """An album of private items only does not exist for the user; with one item to see, it may be renamed, and the
    private one goes with it."""
    client.patch(f"/api/v1/media/{setup.private_id}", json={"add_tags": ["album:secret", "album:trip"]},
                 headers=setup.admin)
    client.patch(f"/api/v1/media/{setup.safe_id}", json={"add_tags": ["album:trip"]}, headers=setup.admin)

    rename = {"name": "journey"}
    assert client.post("/api/v1/albums/secret/rename", json=rename, headers=setup.restricted_user).status_code == 404
    assert client.post("/api/v1/albums/trip/rename", json=rename, headers=setup.restricted_user).status_code == 200
    assert "album:journey" in tags_of(client, setup, setup.private_id)


def expect_video_not_found(path: str, method: str = "GET") -> Callable[[TestClient, Setup], None]:
    """For a route only videos have: the private image is made a video first, so a 404 means it is hidden."""

    def check(client: TestClient, setup: Setup) -> None:
        with client.app.state.database.session() as session:
            session.execute(
                update(MediaModel).where(MediaModel.id == setup.private_id).values(media_kind="video", duration_ms=2000)
            )
            session.commit()

        url = path.format(media_id=setup.private_id)
        assert client.request(method, url, headers=setup.admin).status_code != 404  # 200, or 503 without FFmpeg
        assert client.request(method, url, headers=setup.restricted_user).status_code == 404

    return check


# Every route that reads or changes images, and how it must treat a restricted image. A new image route
# must be added here; test_every_media_route_is_checked fails until it is.
ACCESS_RULES = {
    ("GET", "/api/v1/media"): check_search_excludes,
    ("POST", "/api/v1/media"): check_upload_refuses,
    ("POST", "/api/v1/media/bulk-tags"): check_bulk_refuses,
    ("POST", "/api/v1/media/bulk-delete"): check_bulk_delete_refuses,
    ("DELETE", "/api/v1/media/{media_id}"): check_delete_refuses,
    ("GET", "/api/v1/media/{media_id}"): expect_not_found("GET", "/api/v1/media/{media_id}"),
    ("GET", "/api/v1/media/{media_id}/tag-counts"): expect_not_found("GET", "/api/v1/media/{media_id}/tag-counts"),
    ("PATCH", "/api/v1/media/{media_id}"): expect_not_found("PATCH", "/api/v1/media/{media_id}"),
    ("GET", "/api/v1/media/{media_id}/file"): expect_not_found("GET", "/api/v1/media/{media_id}/file"),
    ("GET", "/api/v1/media/{media_id}/thumbnail"): expect_not_found("GET", "/api/v1/media/{media_id}/thumbnail"),
    ("GET", "/api/v1/media/{media_id}/storyboard"): expect_video_not_found("/api/v1/media/{media_id}/storyboard"),
    ("GET", "/api/v1/media/{media_id}/storyboard/sprite"): expect_video_not_found(
        "/api/v1/media/{media_id}/storyboard/sprite"
    ),
    ("POST", "/api/v1/media/{media_id}/stream"): expect_video_not_found("/api/v1/media/{media_id}/stream", "POST"),
    ("POST", "/api/v1/media/{media_id}/rotation"): expect_not_found("POST", "/api/v1/media/{media_id}/rotation"),
    ("GET", "/api/v1/tags"): check_autocomplete_hides,
    ("GET", "/api/v1/albums"): check_albums_leave_it_out,
    ("POST", "/api/v1/albums/{name}/order"): check_album_move_refuses,
    ("POST", "/api/v1/albums/{name}/rename"): check_album_rename_needs_a_visible_item,
}


@pytest.mark.parametrize("route", list(ACCESS_RULES), ids=[f"{method} {path}" for method, path in ACCESS_RULES])
def test_restricted_item_stays_hidden_on_every_route(
    client: TestClient, setup: Setup, route: tuple[str, str]
) -> None:
    ACCESS_RULES[route](client, setup)


def test_every_media_route_is_checked(client: TestClient) -> None:
    """Reads the routes from the API schema, which lists every REST route the app serves."""
    image_routes = {
        (method.upper(), path)
        for path, operations in client.app.openapi()["paths"].items()
        if path.startswith(("/api/v1/media", "/api/v1/tags", "/api/v1/albums"))
        for method in operations
    }

    assert image_routes == set(ACCESS_RULES), "Add the new image route to ACCESS_RULES with its expected behaviour."
