# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db.services.auth import AuthService, Role

PASSWORD = "correct horse battery"
USERS = "/api/v1/admin/users"


@pytest.fixture
def auth(client: TestClient) -> AuthService:
    return client.app.state.auth


def token_for(client: TestClient, auth: AuthService, username: str, role: Role) -> dict[str, str]:
    auth.create_user(username, PASSWORD, role)
    response = client.post(
        "/api/v1/auth/tokens", json={"username": username, "password": PASSWORD, "device_name": "test"}
    )
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.fixture
def admin_headers(client: TestClient, auth: AuthService) -> dict[str, str]:
    return token_for(client, auth, "admin_user", Role.ADMIN)


def create(client: TestClient, admin_headers: dict[str, str], body: dict) -> Response:
    return client.post(USERS, json={"password": PASSWORD} | body, headers=admin_headers)


def test_creating_a_user_needs_a_token(client: TestClient) -> None:
    assert client.post(USERS, json={"username": "new", "password": PASSWORD}).status_code == 401


def test_creating_a_user_is_forbidden_for_normal_users(client: TestClient, auth: AuthService) -> None:
    user_headers = token_for(client, auth, "restricted_user", Role.USER)

    response = client.post(USERS, json={"username": "new", "password": PASSWORD}, headers=user_headers)

    assert (response.status_code, response.json()["code"]) == (403, "forbidden")


def test_creates_a_user(client: TestClient, auth: AuthService, admin_headers: dict[str, str]) -> None:
    response = create(client, admin_headers, {"username": "Restricted_User"})

    assert response.status_code == 201
    created = response.json()
    assert {key: created[key] for key in ("username", "role", "restricted_tags", "restrictions_active")} == {
        "username": "restricted_user",
        "role": "user",
        "restricted_tags": [],
        "restrictions_active": True,
    }
    assert created["created_at"].endswith("Z")
    assert [user.username for user in auth.list_users()] == ["admin_user", "restricted_user"]


def test_existing_username_is_a_conflict(client: TestClient, admin_headers: dict[str, str]) -> None:
    response = create(client, admin_headers, {"username": "ADMIN_USER"})

    assert (response.status_code, response.json()["code"]) == (409, "already_exists")


def test_no_one_can_be_made_an_admin(client: TestClient, auth: AuthService, admin_headers: dict[str, str]) -> None:
    response = create(client, admin_headers, {"username": "second", "role": "admin"})

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body.role"
    assert [user.role for user in auth.list_users()] == [Role.ADMIN]


def test_creates_a_user_with_restricted_tags(client: TestClient, admin_headers: dict[str, str]) -> None:
    response = create(
        client, admin_headers, {"username": "restricted_user", "restricted_tags": ["rating:private", "character:*"]}
    )

    assert response.status_code == 201
    assert response.json()["restricted_tags"] == ["character:*", "rating:private"]


def test_invalid_term_creates_no_user(client: TestClient, auth: AuthService, admin_headers: dict[str, str]) -> None:
    response = create(
        client, admin_headers, {"username": "restricted_user", "restricted_tags": ["rating:private", "-x"]}
    )

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body.restricted_tags.1"
    assert [user.username for user in auth.list_users()] == ["admin_user"]
