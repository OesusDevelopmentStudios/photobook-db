# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.auth import AuthService, Role

from ...helpers import PASSWORD


def log_in(client: TestClient, username: str, device_name: str = "laptop") -> str:
    response = client.post(
        "/api/v1/auth/tokens", json={"username": username, "password": PASSWORD, "device_name": device_name}
    )
    assert response.status_code == 201
    return response.json()["token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_login_returns_token_and_user(client: TestClient, auth: AuthService) -> None:
    user = auth.create_user("restricted_user", PASSWORD, Role.USER)

    response = client.post(
        "/api/v1/auth/tokens", json={"username": "restricted_user", "password": PASSWORD, "device_name": "laptop"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["token"].startswith("pk_")
    assert body["user"] == {"id": user.id, "username": "restricted_user", "role": "user", "may_delete_media": False}


def test_login_says_whether_the_user_may_delete(client: TestClient, auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER, may_delete_media=True)

    response = client.post(
        "/api/v1/auth/tokens", json={"username": "restricted_user", "password": PASSWORD, "device_name": "laptop"}
    )

    assert response.json()["user"]["may_delete_media"] is True


def test_wrong_password_is_not_authenticated(client: TestClient, auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)

    response = client.post(
        "/api/v1/auth/tokens",
        json={"username": "restricted_user", "password": "wrong password", "device_name": "laptop"},
    )

    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"
    assert response.headers["www-authenticate"] == "Bearer"


def test_login_without_device_name_is_invalid(client: TestClient) -> None:
    response = client.post("/api/v1/auth/tokens", json={"username": "restricted_user", "password": PASSWORD})

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body.device_name"


def test_too_many_failed_logins_are_refused_for_a_while(client: TestClient, auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    wrong_login = {"username": "restricted_user", "password": "wrong password", "device_name": "laptop"}
    for _ in range(10):
        client.post("/api/v1/auth/tokens", json=wrong_login)

    response = client.post("/api/v1/auth/tokens", json=wrong_login)

    assert response.status_code == 429
    assert response.json()["code"] == "too_many_attempts"
    assert int(response.headers["retry-after"]) > 0


def test_me_returns_the_logged_in_user(client: TestClient, auth: AuthService) -> None:
    user = auth.create_user("restricted_user", PASSWORD, Role.USER)
    token = log_in(client, "restricted_user")

    response = client.get("/api/v1/auth/me", headers=bearer(token))

    assert response.status_code == 200
    assert response.json() == {
        "id": user.id, "username": "restricted_user", "role": "user", "may_delete_media": False
    }


def test_me_follows_a_changed_delete_permission(client: TestClient, auth: AuthService) -> None:
    """The app reads it again when it connects, so a change needs no new login."""
    user = auth.create_user("restricted_user", PASSWORD, Role.USER)
    token = log_in(client, "restricted_user")

    auth.update_user(user.id, may_delete_media=True)

    assert client.get("/api/v1/auth/me", headers=bearer(token)).json()["may_delete_media"] is True


PUBLIC_ROUTES = {("GET", "/api/v1/server/info"), ("POST", "/api/v1/auth/tokens")}


def every_route(client: TestClient) -> list[tuple[str, str]]:
    """From the published schema, so a new route is checked without being listed here."""
    paths = client.app.openapi()["paths"]
    return [(method.upper(), path) for path, operations in paths.items() for method in operations]


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer pk_unknown"}, {"Authorization": "Basic a2lkOnBhc3N3b3Jk"}],
    ids=["no token", "unknown token", "not a bearer token"],
)
def test_every_route_but_the_public_ones_needs_a_valid_token(client: TestClient, headers: dict[str, str]) -> None:
    protected = [route for route in every_route(client) if route not in PUBLIC_ROUTES]
    assert len(protected) > 15 and PUBLIC_ROUTES <= set(every_route(client))

    for method, path in protected:
        response = client.request(method, re.sub(r"\{[^}]*\}", "1", path), headers=headers)

        assert response.status_code == 401, f"{method} {path}"
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["code"] == "not_authenticated"


def test_lists_own_devices_and_marks_the_current_one(client: TestClient, auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    laptop_token = log_in(client, "restricted_user", "laptop")
    log_in(client, "restricted_user", "phone")

    response = client.get("/api/v1/auth/tokens", headers=bearer(laptop_token))

    assert response.status_code == 200
    devices = response.json()["items"]
    assert [(device["device_name"], device["is_current"]) for device in devices] == [
        ("laptop", True),
        ("phone", False),
    ]
    assert devices[0]["created_at"].endswith("Z")  # UTC, as the API promises


def test_revoking_the_current_token_logs_out(client: TestClient, auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    token = log_in(client, "restricted_user")
    token_id = client.get("/api/v1/auth/tokens", headers=bearer(token)).json()["items"][0]["id"]

    response = client.delete(f"/api/v1/auth/tokens/{token_id}", headers=bearer(token))

    assert response.status_code == 204
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401


def test_cannot_revoke_another_users_token(client: TestClient, auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    restricted_users_token = log_in(client, "restricted_user")
    restricted_users_token_id = client.get(
        "/api/v1/auth/tokens", headers=bearer(restricted_users_token)
    ).json()["items"][0]["id"]
    admin_token = log_in(client, "admin_user")

    response = client.delete(f"/api/v1/auth/tokens/{restricted_users_token_id}", headers=bearer(admin_token))

    assert response.status_code == 404
    assert client.get("/api/v1/auth/me", headers=bearer(restricted_users_token)).status_code == 200


def test_me_never_names_the_restricted_tags(client: TestClient, auth: AuthService) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)
    client.app.state.access.set_restricted_tags(restricted_user.id, ["rating:private"])

    response = client.get("/api/v1/auth/me", headers=bearer(log_in(client, "restricted_user")))

    assert "rating:private" not in response.text
