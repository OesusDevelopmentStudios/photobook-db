# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from fastapi.testclient import TestClient

from photobook_db.services.auth import UserLimits
from photobook_db.services.tags import TagName

from ...helpers import PASSWORD
from .conftest import token_headers


def test_every_user_can_list_namespaces(client: TestClient, user_headers: dict[str, str]) -> None:
    response = client.get("/api/v1/namespaces", headers=user_headers)

    assert response.status_code == 200
    namespaces = {item["name"]: item for item in response.json()["items"]}
    assert namespaces["rating"] == {
        "name": "rating",
        "single_value": True,
        "is_builtin": True,
        "in_path_template": False,
        "user_editable": True,
        "allowed_values": ["public", "private"],
    }
    assert not {"author", "category", "album"} & namespaces.keys()


def test_users_cannot_edit_the_server_set_namespace(client: TestClient, user_headers: dict[str, str]) -> None:
    items = client.get("/api/v1/namespaces", headers=user_headers).json()["items"]

    assert [item["name"] for item in items if not item["user_editable"]] == ["meta"]


def test_in_path_template_follows_the_stored_template(client: TestClient, user_headers: dict[str, str]) -> None:
    client.app.state.tags.create_namespace("weather", single_value=False)
    client.app.state.storage.set_path_template("{weather}/{year}")

    items = client.get("/api/v1/namespaces", headers=user_headers).json()["items"]

    assert {item["name"] for item in items if item["in_path_template"]} == {"weather"}


def test_ratings_list_their_allowed_values(client: TestClient, user_headers: dict[str, str]) -> None:
    def rating_values() -> list[str] | None:
        items = client.get("/api/v1/namespaces", headers=user_headers).json()["items"]
        return next(item["allowed_values"] for item in items if item["name"] == "rating")

    assert rating_values() == ["public", "private"]

    client.app.state.tag_admin.create_tag("rating:secret")
    client.app.state.tag_admin.delete_tag(TagName("rating", "private"), None)

    assert rating_values() == ["public", "secret"]


def test_a_limited_user_is_offered_only_the_ratings_they_may_give(client: TestClient) -> None:
    client.app.state.auth.create_user("restricted_user", PASSWORD, limits=UserLimits((), "public"))

    items = client.get("/api/v1/namespaces", headers=token_headers(client, "restricted_user")).json()["items"]

    assert next(item["allowed_values"] for item in items if item["name"] == "rating") == ["public"]
