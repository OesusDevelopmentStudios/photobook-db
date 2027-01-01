# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A deleted media item is hidden on every route, from the admin too, as if it did not exist; nothing counts it. Only
an upload of its file brings it back. The admin uploads two photos, both in the album trip and tagged summer, and
deletes one of them."""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.access import Restrictions
from photobook_db.services.auth import Role

from ...helpers import (
    PASSWORD, album_id, album_path, delete_item, delete_media, jpeg_bytes, link_media, make_video, media_id_of,
    shown_ids, tags_of_item, upload,
)
from .conftest import token_headers


@dataclass
class Setup:
    admin: dict[str, str]  # request headers
    user: dict[str, str]
    user_id: int
    kept_id: int
    deleted_id: int
    deleted_bytes: bytes


@pytest.fixture
def setup(client: TestClient) -> Setup:
    admin_id = client.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN).id
    admin = token_headers(client, "admin_user")
    user_id = client.app.state.auth.create_user("restricted_user", PASSWORD).id
    user = token_headers(client, "restricted_user")
    deleted_bytes = jpeg_bytes("red", (8, 8))
    # The deleted one first: in the album, it would be the cover.
    deleted_tags = ["album:trip", "album:gone", "summer", "only_deleted"]
    deleted_id = upload(client, admin, deleted_bytes, tags=deleted_tags).json()["id"]
    kept_id = upload(client, admin, jpeg_bytes("green", (8, 8)), tags=["album:trip", "summer"]).json()["id"]
    deleter = client.app.state.auth.update_user(admin_id, may_delete_media=True)
    client.app.state.deletions.delete_media([deleted_id], deleter, Restrictions([]))
    return Setup(admin, user, user_id, kept_id, deleted_id, deleted_bytes)


def everyone(setup: Setup) -> list[dict[str, str]]:
    return [setup.admin, setup.user]


def expect_not_found(method: str, path: str) -> Callable[[TestClient, Setup], None]:
    def check(client: TestClient, setup: Setup) -> None:
        body = {"degrees": 90} if method == "POST" else None
        for headers in everyone(setup):
            response = client.request(method, path.format(item_id=setup.deleted_id), json=body, headers=headers)
            assert response.status_code == 404

    return check


def expect_video_not_found(path: str, method: str = "GET") -> Callable[[TestClient, Setup], None]:
    """For a route only videos have: both items are made videos, so the kept one shows the route works."""

    def check(client: TestClient, setup: Setup) -> None:
        make_video(client, setup.deleted_id)
        make_video(client, setup.kept_id)
        for headers in everyone(setup):
            assert client.request(method, path.format(item_id=setup.kept_id), headers=headers).status_code != 404
            assert client.request(method, path.format(item_id=setup.deleted_id), headers=headers).status_code == 404

    return check


def check_search_leaves_it_out(client: TestClient, setup: Setup) -> None:
    for headers in everyone(setup):
        body = client.get("/api/v1/media", params={"q": "summer"}, headers=headers).json()
        assert (shown_ids(body), body["total"]) == ([setup.kept_id], 1)


def check_upload_brings_it_back(client: TestClient, setup: Setup) -> None:
    """Its file uploaded again: as if Undo had brought it back, with the upload's tags too."""
    response = upload(client, setup.user, setup.deleted_bytes, tags=["beach"])
    assert (response.status_code, response.json()["id"]) == (201, setup.deleted_id)
    assert {"general:beach", "general:summer", "album:trip"} <= set(tags_of_item(client, setup.deleted_id))
    assert client.get(f"/api/v1/items/{setup.deleted_id}", headers=setup.admin).status_code == 200


def check_bulk_refuses(client: TestClient, setup: Setup) -> None:
    body = {"item_ids": [setup.kept_id, setup.deleted_id], "add_tags": ["beach"]}
    assert client.post("/api/v1/items/bulk-tags", json=body, headers=setup.admin).status_code == 404
    assert "general:beach" not in client.get(f"/api/v1/items/{setup.kept_id}", headers=setup.admin).json()["tags"]


def check_media_change_refuses(client: TestClient, setup: Setup) -> None:
    """All or nothing"""
    media_ids = [media_id_of(client.app.state.database, one) for one in (setup.kept_id, setup.deleted_id)]
    body = {"media_ids": media_ids, "add_authors": ["sample_artist"]}
    assert client.post("/api/v1/media/bulk-change", json=body, headers=setup.admin).status_code == 404
    assert "author:sample_artist" not in tags_of_item(client, setup.kept_id)


def check_linking_refuses(client: TestClient, setup: Setup) -> None:
    assert link_media(client, setup.admin, setup.kept_id, setup.deleted_id).status_code == 404


def check_order_refuses(client: TestClient, setup: Setup) -> None:
    """As one of them, and as the media itself"""
    link = [setup.kept_id, upload(client, setup.admin, jpeg_bytes("yellow", (8, 8)), tags=[]).json()["id"]]
    client.app.state.deletions.undo_media_deletion(setup.deleted_id)
    assert link_media(client, setup.admin, setup.deleted_id, *link).status_code == 200
    assert delete_item(client, setup.admin, setup.deleted_id).status_code == 204

    path = f"/api/v1/media/{media_id_of(client.app.state.database, setup.kept_id)}/order"
    for order, status in (([setup.deleted_id, *link], 409), (link[::-1], 204)):
        assert client.post(path, json={"item_ids": order}, headers=setup.admin).status_code == status

    assert delete_media(client, setup.admin, setup.kept_id).status_code == 200
    assert client.post(path, json={"item_ids": link}, headers=setup.admin).status_code == 404


def check_variants_leave_it_out(client: TestClient, setup: Setup) -> None:
    """Linked before it was deleted"""
    hidden_media = media_id_of(client.app.state.database, setup.deleted_id)
    assert client.get(f"/api/v1/media/{hidden_media}", headers=setup.admin).status_code == 404
    third_id = upload(client, setup.admin, jpeg_bytes("yellow", (8, 8)), tags=[]).json()["id"]
    client.app.state.deletions.undo_media_deletion(setup.deleted_id)
    assert link_media(client, setup.admin, setup.deleted_id, setup.kept_id, third_id).status_code == 200
    assert delete_item(client, setup.admin, setup.deleted_id).status_code == 204

    for headers in everyone(setup):
        media_id = media_id_of(client.app.state.database, setup.kept_id)
        media = client.get(f"/api/v1/media/{media_id}", headers=headers).json()
        assert [variant["id"] for variant in media["variants"]] == [setup.kept_id, third_id]
        assert (media["shown"]["id"], media["variant_count"]) == (setup.kept_id, 2)


def check_bulk_delete_refuses(client: TestClient, setup: Setup) -> None:
    client.app.state.auth.update_user(setup.user_id, may_delete_media=True)
    assert delete_media(client, setup.user, setup.kept_id, setup.deleted_id).status_code == 404
    assert client.get(f"/api/v1/items/{setup.kept_id}", headers=setup.user).status_code == 200  # all or nothing


def check_deleting_refuses(client: TestClient, setup: Setup) -> None:
    assert delete_item(client, setup.admin, setup.deleted_id).status_code == 404


def check_tag_counts_leave_it_out(client: TestClient, setup: Setup) -> None:
    expect_not_found("GET", "/api/v1/items/{item_id}/tag-counts")(client, setup)
    counts = client.get(f"/api/v1/items/{setup.kept_id}/tag-counts", headers=setup.admin).json()["items"]
    assert {item["tag"]: item["media_count"] for item in counts}["general:summer"] == 1


def check_suggestions_do_not_count_it(client: TestClient, setup: Setup) -> None:
    items = client.get("/api/v1/tags", params={"prefix": "general:"}, headers=setup.admin).json()["items"]
    assert {item["tag"]: item["media_count"] for item in items} == {"general:summer": 1, "general:only_deleted": 0}


def check_albums_leave_it_out(client: TestClient, setup: Setup) -> None:
    for headers in everyone(setup):
        response = client.get("/api/v1/albums", headers=headers)
        albums = [(album["tag"], album["media_count"], album["cover"]["id"]) for album in response.json()["items"]]
        assert albums == [("trip", 1, setup.kept_id)]


def check_album_tags_leave_it_out(client: TestClient, setup: Setup) -> None:
    client.app.state.albums.change("gone", add_tags=["summer"])
    params = {"prefix": "general:"}
    assert client.get("/api/v1/album-tags", params=params, headers=setup.admin).json()["items"] == []


def tells_of_no_item(client: TestClient, setup: Setup) -> None:
    """The route gives neither media nor albums."""


def check_album_move_refuses(client: TestClient, setup: Setup) -> None:
    move = album_path(client, "trip") + "/order"
    deleted, kept = (media_id_of(client.app.state.database, one) for one in (setup.deleted_id, setup.kept_id))
    for body in ({"media_ids": [deleted], "before_media_id": None},
                 {"media_ids": [kept], "before_media_id": deleted}):
        assert client.post(move, json=body, headers=setup.admin).status_code == 404


def check_album_leaves_it_out(client: TestClient, setup: Setup) -> None:
    """An album of a deleted item only is an empty one."""
    for tag, media_count, cover in (("trip", 1, setup.kept_id), ("gone", 0, None)):
        album = client.get(album_path(client, tag), headers=setup.admin).json()
        assert album["media_count"] == media_count
        assert (album["cover"] or {"id": None})["id"] == cover


def check_new_album(client: TestClient, setup: Setup) -> None:
    """The album is still there for Undo, so another cannot have its tag."""
    assert client.post("/api/v1/albums", json={"tag": "gone"}, headers=setup.admin).status_code == 409


def check_bulk_album_change(client: TestClient, setup: Setup) -> None:
    """An album of a deleted item only is an empty one, here too."""
    body = {"album_ids": [album_id(client.app.state.database, tag) for tag in ("trip", "gone")], "add_tags": ["beach"]}
    response = client.post("/api/v1/albums/bulk-change", json=body, headers=setup.user)
    assert [album["media_count"] for album in response.json()["items"]] == [1, 0]


def check_merge_takes_it_along(client: TestClient, setup: Setup) -> None:
    """So that Undo finds it in the album that stays."""
    body = {"other_id": album_id(client.app.state.database, "gone")}
    response = client.post(album_path(client, "trip") + "/merge", json=body, headers=setup.admin)
    assert response.json()["media_count"] == 1
    tags = [str(tag) for tag in client.app.state.media.get_media(setup.deleted_id).tags]
    assert "album:trip" in tags and "album:gone" not in tags


def check_album_change(client: TestClient, setup: Setup) -> None:
    """The album takes it along, so Undo finds it there."""
    assert client.patch(album_path(client, "trip"), json={"tag": "journey"}, headers=setup.admin).status_code == 200
    assert "album:journey" in [str(tag) for tag in client.app.state.media.get_media(setup.deleted_id).tags]


# Every route that reads or changes media, and how it must treat a deleted item. A new media route must be added here;
# test_every_media_route_is_checked fails until it is.
DELETED_RULES = {
    ("GET", "/api/v1/media"): check_search_leaves_it_out,
    ("POST", "/api/v1/media"): check_upload_brings_it_back,
    ("POST", "/api/v1/items/bulk-tags"): check_bulk_refuses,
    ("POST", "/api/v1/media/bulk-change"): check_media_change_refuses,
    ("POST", "/api/v1/media/bulk-delete"): check_bulk_delete_refuses,
    ("POST", "/api/v1/media/link"): check_linking_refuses,
    ("GET", "/api/v1/media/{media_id}"): check_variants_leave_it_out,
    ("POST", "/api/v1/media/{media_id}/order"): check_order_refuses,
    ("DELETE", "/api/v1/items/{item_id}"): check_deleting_refuses,
    ("POST", "/api/v1/items/{item_id}/unlink"): expect_not_found("POST", "/api/v1/items/{item_id}/unlink"),
    ("GET", "/api/v1/items/{item_id}"): expect_not_found("GET", "/api/v1/items/{item_id}"),
    ("GET", "/api/v1/items/{item_id}/tag-counts"): check_tag_counts_leave_it_out,
    ("GET", "/api/v1/items/{item_id}/file"): expect_not_found("GET", "/api/v1/items/{item_id}/file"),
    ("GET", "/api/v1/items/{item_id}/thumbnail"): expect_not_found("GET", "/api/v1/items/{item_id}/thumbnail"),
    ("GET", "/api/v1/items/{item_id}/storyboard"): expect_video_not_found("/api/v1/items/{item_id}/storyboard"),
    ("GET", "/api/v1/items/{item_id}/storyboard/sprite"): expect_video_not_found(
        "/api/v1/items/{item_id}/storyboard/sprite"
    ),
    ("POST", "/api/v1/items/{item_id}/stream"): expect_video_not_found("/api/v1/items/{item_id}/stream", "POST"),
    ("GET", "/api/v1/items/{item_id}/rotation"): expect_not_found("GET", "/api/v1/items/{item_id}/rotation"),
    ("POST", "/api/v1/items/{item_id}/rotation"): expect_not_found("POST", "/api/v1/items/{item_id}/rotation"),
    ("GET", "/api/v1/tags"): check_suggestions_do_not_count_it,
    ("GET", "/api/v1/albums"): check_albums_leave_it_out,
    ("POST", "/api/v1/albums"): check_new_album,
    ("POST", "/api/v1/albums/bulk-change"): check_bulk_album_change,
    ("GET", "/api/v1/albums/{album_id}"): check_album_leaves_it_out,
    ("PATCH", "/api/v1/albums/{album_id}"): check_album_change,
    ("POST", "/api/v1/albums/{album_id}/merge"): check_merge_takes_it_along,
    ("POST", "/api/v1/albums/{album_id}/distinct"): tells_of_no_item,
    ("POST", "/api/v1/albums/{album_id}/order"): check_album_move_refuses,
    ("GET", "/api/v1/album-tags"): check_album_tags_leave_it_out,
    ("GET", "/api/v1/album-namespaces"): tells_of_no_item,
}


@pytest.mark.parametrize("route", list(DELETED_RULES), ids=[f"{method} {path}" for method, path in DELETED_RULES])
def test_deleted_item_is_hidden_on_every_route(client: TestClient, setup: Setup, route: tuple[str, str]) -> None:
    DELETED_RULES[route](client, setup)


def test_every_media_route_is_checked(client: TestClient) -> None:
    """Reads the routes from the API schema, which lists every REST route the app serves."""
    media_routes = {
        (method.upper(), path)
        for path, operations in client.app.openapi()["paths"].items()
        if path.startswith(("/api/v1/media", "/api/v1/items", "/api/v1/tags", "/api/v1/album"))
        for method in operations
    }

    assert media_routes == set(DELETED_RULES), "Add the new media route to DELETED_RULES with its expected behaviour."


def test_a_stream_url_from_before_stops_working(client: TestClient) -> None:
    admin_id = client.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN).id
    admin = token_headers(client, "admin_user")
    video_id = upload(client, admin, jpeg_bytes("blue", (8, 8)), tags=[]).json()["id"]
    make_video(client, video_id)
    url = client.post(f"/api/v1/items/{video_id}/stream", headers=admin).json()["url"]
    assert client.get(url).status_code == 200

    deleter = client.app.state.auth.update_user(admin_id, may_delete_media=True)
    client.app.state.deletions.delete_media([video_id], deleter, Restrictions([]))

    assert client.get(url).status_code == 404
