# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db.services.auth import AuthService, Role

from ...helpers import PASSWORD, DiskFull
from .conftest import log_in

USERS = "/api/v1/admin/users"


def create(client: TestClient, admin_headers: dict[str, str], body: dict) -> Response:
    return client.post(USERS, json={"password": PASSWORD} | body, headers=admin_headers)


def test_creating_a_user_is_forbidden_for_normal_users(client: TestClient, auth: AuthService) -> None:
    user_headers = log_in(client, "restricted_user", Role.USER)

    response = client.post(USERS, json={"username": "new", "password": PASSWORD}, headers=user_headers)

    assert (response.status_code, response.json()["code"]) == (403, "forbidden")


def test_creates_a_user(client: TestClient, auth: AuthService, admin_headers: dict[str, str]) -> None:
    response = create(client, admin_headers, {"username": "Restricted_User"})

    assert response.status_code == 201
    created = response.json()
    fields = (
        "username", "role", "max_rating", "restricted_tags", "restrictions_active", "may_delete_media"
    )
    assert {key: created[key] for key in fields} == {
        "username": "restricted_user",
        "role": "user",
        "max_rating": None,
        "restricted_tags": [],
        "restrictions_active": True,
        "may_delete_media": False,
    }
    assert created["created_at"].endswith("Z")
    assert [user.username for user in auth.list_users()] == ["admin_user", "restricted_user"]


def test_creates_a_user_who_may_delete(client: TestClient, auth: AuthService, admin_headers: dict[str, str]) -> None:
    response = create(client, admin_headers, {"username": "restricted_user", "may_delete_media": True})

    assert response.json()["may_delete_media"] is True
    assert auth.get_user(response.json()["id"]).may_delete_media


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
        client, admin_headers, {
            "username": "restricted_user", "max_rating": "public", "restricted_tags": ["general:draft", "character:*"]
        }
    )

    assert response.status_code == 201
    assert response.json()["restricted_tags"] == ["character:*", "general:draft"]
    assert response.json()["max_rating"] == "public"


@pytest.mark.usefixtures("failing_restriction_writes")
def test_no_user_without_restricted_tags(client: TestClient, auth: AuthService, admin_headers: dict[str, str]) -> None:
    with pytest.raises(DiskFull):
        create(client, admin_headers, {"username": "restricted_user", "restricted_tags": ["general:draft"]})

    assert [user.username for user in auth.list_users()] == ["admin_user"]


def test_invalid_term_creates_no_user(client: TestClient, auth: AuthService, admin_headers: dict[str, str]) -> None:
    response = create(
        client, admin_headers, {"username": "restricted_user", "restricted_tags": ["general:draft", "-x"]}
    )

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body.restricted_tags.1"
    assert [user.username for user in auth.list_users()] == ["admin_user"]
