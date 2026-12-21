# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re

import pytest
from fastapi.testclient import TestClient

SECTIONS = ["Overview", "Users", "Media Tags", "Album Tags", "Ratings", "Recovery", "Settings"]


def sidebar_in(html: str) -> str:
    sidebar = re.search(r'<header class="sidebar">(.*?)</header>', html, re.DOTALL)
    assert sidebar is not None, "the page has no sidebar"
    return sidebar.group(1)


def sections_in(html: str) -> list[str]:
    """What the sidebar links to, without the photobook-db at its top"""
    return re.findall(r'<a href="[^"]*"[^>]*><svg.*?</svg><span>([^<]+)</span></a>', sidebar_in(html), re.DOTALL)


def current_section(html: str) -> str:
    [name] = re.findall(r'aria-current="page"><svg.*?</svg><span>([^<]+)</span></a>', sidebar_in(html), re.DOTALL)
    return name


def test_the_sidebar_has_every_section(admin_browser: TestClient) -> None:
    html = admin_browser.get("/admin").text

    assert sections_in(html) == SECTIONS


@pytest.mark.parametrize(
    ("path", "section"),
    [
        ("/admin", "Overview"),
        ("/admin/users", "Users"),
        ("/admin/users/new", "Users"),
        ("/admin/namespaces", "Media Tags"),
        ("/admin/namespaces/general/tags", "Media Tags"),
        ("/admin/album-tags", "Album Tags"),
        ("/admin/album-tags/category/tags", "Album Tags"),
        ("/admin/ratings", "Ratings"),
        ("/admin/namespaces/rating/tags/public", "Ratings"),
        ("/admin/recovery", "Recovery"),
        ("/admin/settings", "Settings"),
        ("/admin/settings?section=updates", "Settings"),
    ],
)
def test_marks_the_section_of_the_page(admin_browser: TestClient, path: str, section: str) -> None:
    assert current_section(admin_browser.get(path).text) == section


def test_comes_collapsed_once_the_browser_chose_so(admin_browser: TestClient) -> None:
    assert '<body class="with-sidebar">' in admin_browser.get("/admin").text

    admin_browser.cookies.set("photobook_sidebar", "collapsed", path="/admin")

    html = admin_browser.get("/admin/users").text
    assert '<body class="with-sidebar collapsed">' in html
    assert sections_in(html) == SECTIONS  # still named


def test_logs_out_beside_the_username(admin_browser: TestClient) -> None:
    sidebar = sidebar_in(admin_browser.get("/admin").text)

    assert '<span class="username">admin_user</span>' in sidebar
    assert '<form method="post" action="/admin/logout">' in sidebar
    assert 'aria-label="Log out"' in sidebar


def test_the_pages_before_the_login_have_no_sidebar(client: TestClient) -> None:
    assert '<header class="sidebar">' not in client.get("/admin/login").text
