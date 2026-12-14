# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import importlib
import pkgutil
import re
from datetime import timedelta
from urllib.parse import quote

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update

from photobook_db import admin_web
from photobook_db.db.models import ApiToken, User
from photobook_db.services.auth import Role
from photobook_db.utils.time import utc_now

from ..helpers import PASSWORD
from .conftest import csrf_token_in


def log_in(client: TestClient, username: str, password: str = PASSWORD, next: str | None = None) -> Response:
    form = {"username": username, "password": password} | ({} if next is None else {"next": next})
    return client.post("/admin/login", data=form, follow_redirects=False)


@pytest.fixture
def admin(client: TestClient) -> None:
    client.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN)


@pytest.mark.parametrize(
    "page",
    [
        "/admin",
        "/admin/jobs/1",
        "/admin/namespaces",
        "/admin/namespaces/general/tags/summer/delete",
        "/admin/settings",
        "/admin/settings?section=server",  # back to that section, not the first
        "/admin/users",
    ],
)
def test_admin_pages_send_you_to_the_login(client: TestClient, page: str) -> None:
    response = client.get(page, follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (303, f"/admin/login?next={quote(page)}")


def test_login_returns_to_the_page_with_its_query(client: TestClient, admin: None) -> None:
    page = "/admin/settings?section=server"

    response = log_in(client, "admin_user", next=page)

    assert response.headers["location"] == page


def test_login_sets_a_session_cookie_and_returns_to_the_page(client: TestClient, admin: None) -> None:
    response = log_in(client, "admin_user", next="/admin")

    assert (response.status_code, response.headers["location"]) == (303, "/admin")
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("photobook_admin=")
    for attribute in ("HttpOnly", "Path=/admin", "SameSite=strict"):
        assert attribute in cookie
    assert "Max-Age" not in cookie and "expires" not in cookie.lower()  # forgotten when the browser closes
    assert "admin_user" in client.get("/admin").text


@pytest.mark.parametrize(
    "username, password, role, message",
    [
        ("admin_user", "wrong password", Role.ADMIN, "Wrong username or password."),
        ("nobody", PASSWORD, Role.ADMIN, "Wrong username or password."),
        ("restricted_user", PASSWORD, Role.USER, "Only admins can use these pages."),
    ],
    ids=["wrong password", "unknown user", "not an admin"],
)
def test_failed_login_says_why(client: TestClient, username: str, password: str, role: Role, message: str) -> None:
    client.app.state.auth.create_user("restricted_user" if role == Role.USER else "admin_user", PASSWORD, role)

    response = log_in(client, username, password)

    assert response.status_code in (401, 403)
    assert message in response.text
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("next", ["https://example.org/", "//example.org/admin", "/api/v1/media"])
def test_login_never_returns_to_another_site(client: TestClient, admin: None, next: str) -> None:
    assert log_in(client, "admin_user", next=next).headers["location"] == "/admin"


def test_login_page_points_to_the_setup_until_an_admin_exists(client: TestClient) -> None:
    assert 'href="/admin/setup"' in client.get("/admin/login").text


def test_session_ends_after_twelve_hours(admin_browser: TestClient) -> None:
    with admin_browser.app.state.database.session() as session:  # as if the login were 12 hours old
        session.execute(update(ApiToken).values(expires_at=utc_now() - timedelta(seconds=1)))
        session.commit()

    assert admin_browser.get("/admin", follow_redirects=False).status_code == 303


def test_admin_who_became_a_user_is_logged_out(admin_browser: TestClient) -> None:
    with admin_browser.app.state.database.session() as session:  # the role is checked on every request
        session.execute(update(User).values(role=Role.USER))
        session.commit()

    assert admin_browser.get("/admin", follow_redirects=False).status_code == 303


def test_session_is_listed_with_the_devices(admin_browser: TestClient) -> None:
    admin_user = admin_browser.app.state.auth.list_users()[0]

    [token] = admin_browser.app.state.auth.list_tokens(admin_user.id)

    assert token.device_name == "Web admin"
    assert token.expires_at is not None


def test_logout_ends_the_session(admin_browser: TestClient) -> None:
    csrf_token = csrf_token_in(admin_browser.get("/admin").text)

    response = admin_browser.post("/admin/logout", data={"csrf_token": csrf_token}, follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (303, "/admin/login")
    assert admin_browser.app.state.auth.list_tokens(admin_browser.app.state.auth.list_users()[0].id) == []
    assert admin_browser.get("/admin", follow_redirects=False).status_code == 303


def admin_form_paths() -> list[str]:
    """Every form the admin pages take, from each module's router: a new page is in it without being listed here."""
    paths = []
    for module_info in pkgutil.iter_modules(admin_web.__path__):
        router = getattr(importlib.import_module(f"{admin_web.__name__}.{module_info.name}"), "router", None)
        for route in router.routes if router is not None else []:
            if isinstance(route, APIRoute) and "POST" in route.methods:
                paths.append("/admin" + re.sub(r"\{[^}]+\}", "1", route.path))  # any id: the token comes first

    return paths


# Only logging in and setting the server up come before a session, so before its token.
@pytest.mark.parametrize("csrf_token", [None, "0" * 64], ids=["missing", "wrong"])
def test_every_form_needs_the_sessions_csrf_token(admin_browser: TestClient, csrf_token: str | None) -> None:
    data = {} if csrf_token is None else {"csrf_token": csrf_token}
    paths = [path for path in admin_form_paths() if path not in ("/admin/login", "/admin/setup")]

    answers = {path: admin_browser.post(path, data=data, follow_redirects=False) for path in paths}

    assert len(paths) > 20
    assert {path: answer.status_code for path, answer in answers.items()} == dict.fromkeys(paths, 403)
    assert "This form has expired" in answers["/admin/logout"].text
    assert admin_browser.get("/admin", follow_redirects=False).status_code == 200  # still logged in
