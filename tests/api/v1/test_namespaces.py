# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.auth import AuthService, Role
from photobook_db.services.tags import TagName

PASSWORD = "correct horse battery"


def headers_for(client: TestClient, username: str, role: Role) -> dict[str, str]:
    auth: AuthService = client.app.state.auth
    auth.create_user(username, PASSWORD, role)
    response = client.post(
        "/api/v1/auth/tokens", json={"username": username, "password": PASSWORD, "device_name": "test"}
    )
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.fixture
def user_headers(client: TestClient) -> dict[str, str]:
    return headers_for(client, "restricted_user", Role.USER)


def test_listing_needs_a_login(client: TestClient) -> None:
    assert client.get("/api/v1/namespaces").status_code == 401


def test_every_user_can_list_namespaces(client: TestClient, user_headers: dict[str, str]) -> None:
    response = client.get("/api/v1/namespaces", headers=user_headers)

    assert response.status_code == 200
    assert response.json()["items"][0] == {
        "name": "category",
        "single_value": True,
        "is_builtin": True,
        "in_path_template": True,
        "user_editable": True,
        "allowed_values": ["photo", "artwork"],
    }


def test_users_cannot_edit_the_meta_namespace(client: TestClient, user_headers: dict[str, str]) -> None:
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
