# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What a user with restricted tags can see and do. An admin uploads a public and a private image; the user
"restricted_user" is restricted from rating:private."""

import os
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from photobook_db.config import Config
from photobook_db.services.auth import Role
from photobook_db.services.tags import TagName

from ...helpers import (
    PASSWORD, album_id, album_path, change_tags, delete_item, delete_media, jpeg_bytes, link_media, make_video,
    media_id_of, restrict, shown_ids, tags_of_item, upload,
)
from .conftest import log_in, token_headers


@dataclass
class Setup:
    admin: dict[str, str]  # request headers
    restricted_user: dict[str, str]
    restricted_user_id: int
    safe_id: int
    private_id: int
    private_bytes: bytes


@pytest.fixture
def setup(client: TestClient) -> Setup:
    admin = log_in(client, "admin_user", Role.ADMIN)
    restricted_user_id = client.app.state.auth.create_user("restricted_user", PASSWORD).id
    restrict(client.app.state, restricted_user_id, ["rating:private"])
    private_bytes = jpeg_bytes("red", (8, 8))
    safe_id = upload(client, admin, jpeg_bytes("green", (8, 8)), tags=["rating:public", "summer"]).json()["id"]
    private_id = upload(client, admin, private_bytes, tags=["rating:private", "summer"]).json()["id"]
    restricted_user = token_headers(client, "restricted_user")
    return Setup(admin, restricted_user, restricted_user_id, safe_id, private_id, private_bytes)


def found(client: TestClient, headers: dict[str, str], params: dict[str, object]) -> set[int]:
    body = client.get("/api/v1/media", params=params, headers=headers).json()
    return set(shown_ids(body))


@pytest.mark.parametrize(
    "params",
    [{}, {"q": "rating:private"}, {"q": "summer"}],
    ids=["everything", "searching for the restricted tag", "searching for another of its tags"],
)
def test_search_never_shows_restricted_media(client: TestClient, setup: Setup, params: dict[str, object]) -> None:
    assert setup.private_id not in found(client, setup.restricted_user, params)


def test_admin_sees_everything(client: TestClient, setup: Setup) -> None:
    assert found(client, setup.admin, {}) == {setup.safe_id, setup.private_id}


@pytest.mark.parametrize("suffix", ["", "/file", "/thumbnail"])
def test_restricted_item_does_not_exist_for_the_user(client: TestClient, setup: Setup, suffix: str) -> None:
    assert client.get(f"/api/v1/items/{setup.private_id}{suffix}", headers=setup.restricted_user).status_code == 404
    assert client.get(f"/api/v1/items/{setup.private_id}{suffix}", headers=setup.admin).status_code == 200
    assert client.get(f"/api/v1/items/{setup.safe_id}{suffix}", headers=setup.restricted_user).status_code == 200


def test_restricted_tags_are_never_suggested(client: TestClient, setup: Setup) -> None:
    def suggestions(headers: dict[str, str]) -> list[str]:
        response = client.get("/api/v1/tags", params={"prefix": "rating:"}, headers=headers)
        return [item["tag"] for item in response.json()["items"]]

    assert suggestions(setup.restricted_user) == ["rating:public"]
    assert set(suggestions(setup.admin)) == {"rating:private", "rating:public"}


def test_lifting_a_restriction_applies_at_once(client: TestClient, setup: Setup) -> None:
    restrict(client.app.state, setup.restricted_user_id, [])

    assert setup.private_id in found(client, setup.restricted_user, {})


def test_upload_with_a_restricted_tag_is_refused(client: TestClient, setup: Setup, config: Config) -> None:
    response = upload(client, setup.restricted_user, jpeg_bytes("blue", (8, 8)), tags=["rating:private"])

    assert (response.status_code, response.json()["code"]) == (422, "invalid_tag")
    assert response.json()["tag"] == "rating:private"
    assert "restrict" not in response.text  # as for a malformed tag: nothing says the tag is restricted
    assert os.listdir(config.library_dir / ".incoming") == []
    assert len(found(client, setup.admin, {})) == 2  # only the two of the setup


def test_an_album_cannot_get_the_tag_of_a_restricted_one(client: TestClient, setup: Setup) -> None:
    """Refused as a malformed one is: album_exists would tell."""
    change_tags(client, setup.admin, setup.private_id, ["album:sweets"])
    restrict(client.app.state, setup.restricted_user_id, ["rating:private", "album:sweets"])
    change_tags(client, setup.admin, setup.safe_id, ["album:trip"])

    changed = client.patch(album_path(client, "trip"), json={"tag": "Sweets"}, headers=setup.restricted_user)
    made = client.post("/api/v1/albums", json={"tag": "Sweets"}, headers=setup.restricted_user)

    for response in (changed, made):
        assert (response.status_code, response.json()["code"]) == (422, "invalid_tag")
    assert "album:trip" in tags_of_item(client, setup.safe_id)


def test_duplicate_of_a_restricted_item_does_not_say_which(client: TestClient, setup: Setup) -> None:
    response = upload(client, setup.restricted_user, setup.private_bytes, tags=["summer"])

    assert response.status_code == 409
    assert "existing_item_id" not in response.json()
    assert "sha256" in response.json()


def test_adding_a_restricted_tag_is_refused(client: TestClient, setup: Setup) -> None:
    response = change_tags(client, setup.restricted_user, setup.safe_id, ["rating:private"])

    assert (response.status_code, response.json()["code"]) == (422, "invalid_tag")
    assert "rating:public" in tags_of_item(client, setup.safe_id)


def test_restricted_item_cannot_be_tagged(client: TestClient, setup: Setup) -> None:
    response = change_tags(client, setup.restricted_user, setup.private_id, ["beach"])

    assert response.status_code == 404
    assert "general:beach" not in tags_of_item(client, setup.private_id)


def test_bulk_change_with_a_restricted_item_changes_nothing(client: TestClient, setup: Setup) -> None:
    body = {"item_ids": [setup.safe_id, setup.private_id], "add_tags": ["trip"]}

    response = client.post("/api/v1/items/bulk-tags", json=body, headers=setup.restricted_user)

    assert response.status_code == 404
    assert "general:trip" not in tags_of_item(client, setup.safe_id)


def expect_not_found(method: str, path: str) -> Callable[[TestClient, Setup], None]:
    def check(client: TestClient, setup: Setup) -> None:
        body = {"degrees": 90} if method == "POST" else None
        response = client.request(
            method, path.format(item_id=setup.private_id), json=body, headers=setup.restricted_user
        )
        assert response.status_code == 404

    return check


def check_search_excludes(client: TestClient, setup: Setup) -> None:
    params = {"q": "summer"}
    assert setup.private_id not in found(client, setup.restricted_user, params)
    assert client.get("/api/v1/media", params=params, headers=setup.restricted_user).json()["total"] == 1
    assert client.get("/api/v1/media", params=params, headers=setup.admin).json()["total"] == 2


def check_upload_refuses(client: TestClient, setup: Setup) -> None:
    assert upload(client, setup.restricted_user, jpeg_bytes("blue", (8, 8)), tags=["rating:private"]).status_code == 422
    duplicate = upload(client, setup.restricted_user, setup.private_bytes, tags=[])
    assert duplicate.status_code == 409 and "existing_item_id" not in duplicate.json()


def check_bulk_refuses(client: TestClient, setup: Setup) -> None:
    body = {"item_ids": [setup.private_id], "add_tags": ["beach"]}
    assert client.post("/api/v1/items/bulk-tags", json=body, headers=setup.restricted_user).status_code == 404


def check_media_change_refuses(client: TestClient, setup: Setup) -> None:
    """All or nothing, and a category they are restricted from is none they can give."""
    safe, private = (media_id_of(client.app.state.database, one) for one in (setup.safe_id, setup.private_id))

    def change(*media_ids: int, **changes: object) -> int:
        body = {"media_ids": media_ids, **changes}
        return client.post("/api/v1/media/bulk-change", json=body, headers=setup.restricted_user).status_code

    assert change(safe, private, add_authors=["sample_artist"]) == 404
    assert "author:sample_artist" not in tags_of_item(client, setup.safe_id)
    restrict(client.app.state, setup.restricted_user_id, ["rating:private", "category:photo", "author:sample_*"])
    assert change(safe, category="photo") == 422
    assert change(safe, add_authors=["sample_artist"]) == 422
    assert change(safe, category="artwork") == 200


def check_autocomplete_hides(client: TestClient, setup: Setup) -> None:
    response = client.get("/api/v1/tags", params={"prefix": "rating:"}, headers=setup.restricted_user)
    assert "rating:private" not in [item["tag"] for item in response.json()["items"]]


def check_albums_leave_it_out(client: TestClient, setup: Setup) -> None:
    for media_id in (setup.private_id, setup.safe_id):  # the private one first: for an admin, the cover
        change_tags(client, setup.admin, media_id, ["album:trip"])
    client.app.state.albums.change("trip", rating="public")  # else it is as strict as its private item

    response = client.get("/api/v1/albums", headers=setup.restricted_user)

    albums = [(album["tag"], album["media_count"], album["cover"]["id"]) for album in response.json()["items"]]
    assert albums == [("trip", 1, setup.safe_id)]


def check_linking_refuses(client: TestClient, setup: Setup) -> None:
    assert link_media(client, setup.restricted_user, setup.safe_id, setup.private_id).status_code == 404


def check_order_refuses(client: TestClient, setup: Setup) -> None:
    """A media the user sees nothing of is unknown, and an unseen variant is none of those to order."""
    path = f"/api/v1/media/{media_id_of(client.app.state.database, setup.private_id)}/order"
    order = {"item_ids": [setup.private_id]}
    assert client.post(path, json=order, headers=setup.restricted_user).status_code == 404

    assert link_media(client, setup.admin, setup.private_id, setup.safe_id).status_code == 200
    for item_ids, status in (([setup.safe_id], 204), ([setup.safe_id, setup.private_id], 409)):
        order = {"item_ids": item_ids}
        assert client.post(path, json=order, headers=setup.restricted_user).status_code == status


def check_variants_leave_it_out(client: TestClient, setup: Setup) -> None:
    """Not even how many there are"""
    hidden_media = media_id_of(client.app.state.database, setup.private_id)
    assert client.get(f"/api/v1/media/{hidden_media}", headers=setup.restricted_user).status_code == 404
    third_id = upload(client, setup.admin, jpeg_bytes("yellow", (8, 8)), tags=[]).json()["id"]
    assert link_media(client, setup.admin, setup.private_id, setup.safe_id, third_id).status_code == 200

    path = f"/api/v1/media/{media_id_of(client.app.state.database, setup.safe_id)}"
    media = client.get(path, headers=setup.restricted_user).json()
    assert [variant["id"] for variant in media["variants"]] == [setup.safe_id, third_id]
    assert (media["shown"]["id"], media["variant_count"]) == (setup.safe_id, 2)


def check_bulk_delete_refuses(client: TestClient, setup: Setup) -> None:
    client.app.state.auth.update_user(setup.restricted_user_id, may_delete_media=True)
    assert delete_media(client, setup.restricted_user, setup.safe_id, setup.private_id).status_code == 404
    assert client.get(f"/api/v1/items/{setup.safe_id}", headers=setup.admin).status_code == 200  # all or nothing


def check_deleting_refuses(client: TestClient, setup: Setup) -> None:
    client.app.state.auth.update_user(setup.restricted_user_id, may_delete_media=True)
    assert delete_item(client, setup.restricted_user, setup.private_id).status_code == 404
    assert client.get(f"/api/v1/items/{setup.private_id}", headers=setup.admin).status_code == 200


def check_album_move_refuses(client: TestClient, setup: Setup) -> None:
    """A restricted item can neither move nor be moved before; the others still can."""
    for media_id in (setup.safe_id, setup.private_id):
        change_tags(client, setup.admin, media_id, ["album:trip"])
    client.app.state.albums.change("trip", rating="public")

    move = album_path(client, "trip") + "/order"
    private, safe = (media_id_of(client.app.state.database, one) for one in (setup.private_id, setup.safe_id))
    for body in ({"media_ids": [private], "before_media_id": None},
                 {"media_ids": [safe], "before_media_id": private}):
        assert client.post(move, json=body, headers=setup.restricted_user).status_code == 404

    body = {"media_ids": [safe], "before_media_id": None}
    assert client.post(move, json=body, headers=setup.restricted_user).status_code == 204


def fill_albums(client: TestClient, setup: Setup) -> None:
    """hidden has only the private item, and trip both: open though they are, the user sees nothing in hidden."""
    change_tags(client, setup.admin, setup.private_id, ["album:hidden", "album:trip"])  # first: an admin's cover
    change_tags(client, setup.admin, setup.safe_id, ["album:trip"])
    for tag in ("hidden", "trip"):
        client.app.state.albums.change(tag, rating="public", add_tags=[f"about_{tag}"])


def check_album_leaves_it_out(client: TestClient, setup: Setup) -> None:
    fill_albums(client, setup)

    album = client.get(album_path(client, "trip"), headers=setup.restricted_user).json()
    assert (album["media_count"], album["cover"]["id"]) == (1, setup.safe_id)
    assert client.get(album_path(client, "hidden"), headers=setup.restricted_user).status_code == 404


def check_new_album_does_not_tell(client: TestClient, setup: Setup) -> None:
    """409 only for an album the user knows."""
    fill_albums(client, setup)

    def code(tag: str) -> tuple[int, str]:
        response = client.post("/api/v1/albums", json={"tag": tag}, headers=setup.restricted_user)
        return response.status_code, response.json()["code"]

    assert code("hidden") == (422, "invalid_tag")
    assert code("trip") == (409, "album_exists")


def check_album_change_needs_a_visible_item(client: TestClient, setup: Setup) -> None:
    """With one item to see, the album may get another tag, and the private one goes with it."""
    fill_albums(client, setup)

    change = {"tag": "journey"}
    assert client.patch(album_path(client, "hidden"), json=change, headers=setup.restricted_user).status_code == 404
    assert client.patch(album_path(client, "trip"), json=change, headers=setup.restricted_user).status_code == 200
    assert "album:journey" in tags_of_item(client, setup.private_id)


def check_bulk_album_change_refuses(client: TestClient, setup: Setup) -> None:
    fill_albums(client, setup)

    def change(*albums: str) -> int:
        body = {"album_ids": [album_id(client.app.state.database, tag) for tag in albums], "add_tags": ["seen"]}
        return client.post("/api/v1/albums/bulk-change", json=body, headers=setup.restricted_user).status_code

    assert change("trip", "hidden") == 404
    assert client.app.state.albums.details("trip").tags == (TagName("general", "about_trip"),)
    assert change("trip") == 200


def check_merge_refuses(client: TestClient, setup: Setup) -> None:
    refuses_a_hidden_album(client, setup, "merge")


def refuses_a_hidden_album(client: TestClient, setup: Setup, action: str) -> None:
    """Neither as the one that stays nor as the other"""
    fill_albums(client, setup)
    for tag, other in (("trip", "hidden"), ("hidden", "trip")):
        body = {"other_id": album_id(client.app.state.database, other)}
        path = f"{album_path(client, tag)}/{action}"
        assert client.post(path, json=body, headers=setup.restricted_user).status_code == 404
    assert len(client.get("/api/v1/albums", headers=setup.admin).json()["items"]) == 2


def check_distinct_refuses(client: TestClient, setup: Setup) -> None:
    refuses_a_hidden_album(client, setup, "distinct")


def check_album_tags_leave_its_albums_out(client: TestClient, setup: Setup) -> None:
    fill_albums(client, setup)

    response = client.get("/api/v1/album-tags", headers=setup.restricted_user)
    counts = {item["tag"]: item["album_count"] for item in response.json()["items"] if item["tag"][:5] != "meta:"}
    assert counts == {"general:about_trip": 1}


def tells_of_no_item(client: TestClient, setup: Setup) -> None:
    """The route gives neither media nor albums."""


def expect_video_not_found(path: str, method: str = "GET") -> Callable[[TestClient, Setup], None]:
    """For a route only videos have: the private image is made a video first, so a 404 means it is hidden."""

    def check(client: TestClient, setup: Setup) -> None:
        make_video(client, setup.private_id)
        url = path.format(item_id=setup.private_id)
        assert client.request(method, url, headers=setup.admin).status_code != 404  # 200, or 503 without FFmpeg
        assert client.request(method, url, headers=setup.restricted_user).status_code == 404

    return check


# Every route that reads or changes media, and how it must treat a restricted item. A new media route
# must be added here; test_every_media_route_is_checked fails until it is.
ACCESS_RULES = {
    ("GET", "/api/v1/media"): check_search_excludes,
    ("POST", "/api/v1/media"): check_upload_refuses,
    ("POST", "/api/v1/items/bulk-tags"): check_bulk_refuses,
    ("POST", "/api/v1/media/bulk-change"): check_media_change_refuses,
    ("POST", "/api/v1/media/bulk-delete"): check_bulk_delete_refuses,
    ("POST", "/api/v1/media/link"): check_linking_refuses,
    ("GET", "/api/v1/media/{media_id}"): check_variants_leave_it_out,
    ("POST", "/api/v1/media/{media_id}/order"): check_order_refuses,
    ("DELETE", "/api/v1/items/{item_id}"): check_deleting_refuses,
    ("POST", "/api/v1/items/{item_id}/unlink"): expect_not_found("POST", "/api/v1/items/{item_id}/unlink"),
    ("GET", "/api/v1/items/{item_id}"): expect_not_found("GET", "/api/v1/items/{item_id}"),
    ("GET", "/api/v1/items/{item_id}/tag-counts"): expect_not_found("GET", "/api/v1/items/{item_id}/tag-counts"),
    ("GET", "/api/v1/items/{item_id}/file"): expect_not_found("GET", "/api/v1/items/{item_id}/file"),
    ("GET", "/api/v1/items/{item_id}/thumbnail"): expect_not_found("GET", "/api/v1/items/{item_id}/thumbnail"),
    ("GET", "/api/v1/items/{item_id}/storyboard"): expect_video_not_found("/api/v1/items/{item_id}/storyboard"),
    ("GET", "/api/v1/items/{item_id}/storyboard/sprite"): expect_video_not_found(
        "/api/v1/items/{item_id}/storyboard/sprite"
    ),
    ("POST", "/api/v1/items/{item_id}/stream"): expect_video_not_found("/api/v1/items/{item_id}/stream", "POST"),
    ("GET", "/api/v1/items/{item_id}/rotation"): expect_not_found("GET", "/api/v1/items/{item_id}/rotation"),
    ("POST", "/api/v1/items/{item_id}/rotation"): expect_not_found("POST", "/api/v1/items/{item_id}/rotation"),
    ("GET", "/api/v1/tags"): check_autocomplete_hides,
    ("GET", "/api/v1/albums"): check_albums_leave_it_out,
    ("POST", "/api/v1/albums"): check_new_album_does_not_tell,
    ("POST", "/api/v1/albums/bulk-change"): check_bulk_album_change_refuses,
    ("GET", "/api/v1/albums/{album_id}"): check_album_leaves_it_out,
    ("PATCH", "/api/v1/albums/{album_id}"): check_album_change_needs_a_visible_item,
    ("POST", "/api/v1/albums/{album_id}/merge"): check_merge_refuses,
    ("POST", "/api/v1/albums/{album_id}/distinct"): check_distinct_refuses,
    ("POST", "/api/v1/albums/{album_id}/order"): check_album_move_refuses,
    ("GET", "/api/v1/album-tags"): check_album_tags_leave_its_albums_out,
    ("GET", "/api/v1/album-namespaces"): tells_of_no_item,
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
        if path.startswith(("/api/v1/media", "/api/v1/items", "/api/v1/tags", "/api/v1/album"))
        for method in operations
    }

    assert image_routes == set(ACCESS_RULES), "Add the new image route to ACCESS_RULES with its expected behaviour."
