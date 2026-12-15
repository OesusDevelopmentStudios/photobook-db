# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A browser logged in to the admin pages: the test client keeps the session cookie like a browser."""

import importlib
import pkgutil
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db import admin_web
from photobook_db.services.auth import Role
from photobook_db.services.tags import TagsService

from ..helpers import PASSWORD


def csrf_token_in(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
    assert match is not None, "the page has no form with a CSRF token"
    return match.group(1)


@pytest.fixture
def admin_browser(client: TestClient) -> TestClient:
    client.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    response = client.post("/admin/login", data={"username": "admin_user", "password": PASSWORD})
    assert response.status_code == 200  # followed the redirect to the overview
    return client


@pytest.fixture
def tags(admin_browser: TestClient) -> TagsService:
    return admin_browser.app.state.tags


def admin_routes() -> list[APIRoute]:
    """Every page and form, from each module's router: a new one is in it without being listed here."""
    modules = [importlib.import_module(f"{admin_web.__name__}.{info.name}") for info in
               pkgutil.iter_modules(admin_web.__path__)]
    routers = [module.router for module in modules if hasattr(module, "router")]
    return [route for router in routers for route in router.routes if isinstance(route, APIRoute)]


def admin_path(route: APIRoute, value: object, **values: object) -> str:
    """The route's address with this value for its parameters, but for those in `values`."""
    return "/admin" + re.sub(r"\{([^}:]+)[^}]*\}", lambda match: str(values.get(match[1], value)), route.path)


def post(browser: TestClient, path: str, **fields: str) -> Response:
    """Sends a form with the CSRF token of the logged-in session."""
    form = {"csrf_token": csrf_token_in(browser.get("/admin/namespaces").text)} | fields
    return browser.post(path, data=form, follow_redirects=False)
