# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A browser logged in to the admin pages: the test client keeps the session cookie like a browser."""

import importlib
import pkgutil
import re
from dataclasses import dataclass, field

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db import admin_web
from photobook_db.services.auth import Role
from photobook_db.services.auto_tagging import AutoTaggingSettings, CategoryState, HardwareCheck, Suitability
from photobook_db.services.auto_tagging._availability import GIB, Machine
from photobook_db.services.tags import TagName, TagsService

from ..helpers import PASSWORD


@pytest.fixture
def admin_browser(client: TestClient) -> TestClient:
    client.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    response = client.post("/admin/login", data={"username": "admin_user", "password": PASSWORD})
    assert response.status_code == 200  # followed the redirect to the overview
    return client


@pytest.fixture
def tags(admin_browser: TestClient) -> TagsService:
    return admin_browser.app.state.tags


SCRAPS = TagName("category", "scraps")  # categories of the admin's, with names no code knows
SKETCHBOOK = TagName("category", "sketchbook")
MACHINE = Machine("x86_64", True, 8, 16 * GIB, 100 * GIB)
SUITABLE = HardwareCheck(Suitability.SUITABLE, MACHINE, {"drawings": 1.29, "photos": 0.114}, [])


@dataclass
class FakeTagger:
    """Stands in for the tagger's thread: what it did in each category."""

    states: dict[TagName, CategoryState] = field(default_factory=dict)
    automatic: dict[TagName | None, int] = field(default_factory=dict)  # items with automatic tags; None: of all
    tag_counts: dict[TagName, dict[str, int]] = field(default_factory=dict)  # a category's, by automatic tag
    removed: list[TagName | None] = field(default_factory=list)  # each removal of automatic tags, None: of all

    def state(self, category: TagName) -> CategoryState:
        return self.states.get(category, CategoryState())

    def items_with_automatic_tags(self, category: TagName | None = None) -> int:
        return self.automatic.get(category, 0)

    def automatic_tag_counts(self, category: TagName) -> dict[str, int]:
        return self.tag_counts.get(category, {})

    def remove_automatic_tags(self, category: TagName | None = None) -> None:
        self.removed.append(category)


@dataclass
class Edition:
    """The auto-tagging edition: the browser, the stand-in for the tagger, and this start's hardware check."""

    browser: TestClient
    tagger: FakeTagger
    hardware: HardwareCheck | None

    @property
    def settings(self) -> AutoTaggingSettings:
        return self.browser.app.state.auto_tagging


@pytest.fixture
def edition(admin_browser: TestClient) -> Edition:
    """With two categories of the admin's, after those the server starts with."""
    state = admin_browser.app.state
    for category in (SCRAPS, SKETCHBOOK):
        state.tag_admin.create_tag(str(category))

    started = Edition(admin_browser, FakeTagger(), SUITABLE)
    state.auto_tagging = AutoTaggingSettings(
        state.database, state.settings, state.tags, state.access, lambda: started.hardware
    )
    state.auto_tagger = started.tagger
    return started


def live_parts(html: str) -> dict[str, str]:
    """Each part marked data-live, by its id."""
    parts = re.findall(r'(<(\w+) id="([^"]+)"[^>]* data-live[ >].*?</\2>)', html, re.DOTALL)
    return {part_id: part for part, _tag, part_id in parts}


def admin_routes() -> list[APIRoute]:
    """Every page and form, from each module's router: a new one is in it without being listed here."""
    modules = [importlib.import_module(f"{admin_web.__name__}.{info.name}") for info in
               pkgutil.iter_modules(admin_web.__path__)]
    routers = [module.router for module in modules if hasattr(module, "router")]
    return [route for router in routers for route in router.routes if isinstance(route, APIRoute)]


def admin_path(route: APIRoute, value: object, **values: object) -> str:
    """The route's address with this value for its parameters, but for those in `values`."""
    return "/admin" + re.sub(r"\{([^}:]+)[^}]*\}", lambda match: str(values.get(match[1], value)), route.path)


def post(browser: TestClient, path: str, **fields: str | list[str]) -> Response:
    """Sends a form with the CSRF token of the logged-in session, which is the same on every page."""
    token = re.search(r'name="csrf_token" value="([0-9a-f]+)"', browser.get("/admin/namespaces").text)
    assert token is not None, "the page has no form with a CSRF token"
    return browser.post(path, data={"csrf_token": token[1]} | fields, follow_redirects=False)
