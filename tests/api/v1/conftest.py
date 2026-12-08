# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Logged-in API clients: the request headers of a new user's token."""

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.auth import Role

from ...helpers import PASSWORD


def log_in(
    client: TestClient, username: str, role: Role = Role.USER, may_delete_media: bool = False
) -> dict[str, str]:
    """Creates the user and returns the Bearer headers of a new token."""
    client.app.state.auth.create_user(username, PASSWORD, role, may_delete_media=may_delete_media)
    return token_headers(client, username)


def token_headers(client: TestClient, username: str) -> dict[str, str]:
    """The Bearer headers of a new token of a user that exists."""
    login = {"username": username, "password": PASSWORD, "device_name": "t"}
    return {"Authorization": f"Bearer {client.post('/api/v1/auth/tokens', json=login).json()['token']}"}


@pytest.fixture
def user_headers(client: TestClient) -> dict[str, str]:
    return log_in(client, "restricted_user", Role.USER)


@pytest.fixture
def admin_headers(client: TestClient) -> dict[str, str]:
    return log_in(client, "admin_user", Role.ADMIN)
