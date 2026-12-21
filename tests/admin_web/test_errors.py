# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Errors a page does not catch itself show the web admin's error page; the API keeps its Problem Details."""

import pytest
from fastapi.testclient import TestClient

from .conftest import admin_path, admin_routes, post


def test_a_form_value_fastapi_refuses_shows_the_error_page(admin_browser: TestClient) -> None:
    response = post(admin_browser, "/admin/settings/uploads", max_image_upload_mib="lots", max_video_upload_mib="1")

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")
    assert "Max image upload mib: Input should be a valid integer" in response.text


@pytest.mark.parametrize(
    "path", ["/", "/login", "/admin/no-such-page", "/admin/settings/updates", "/admin/jobs/remove-finished"]
)
def test_an_address_without_a_page_leads_to_the_overview(admin_browser: TestClient, path: str) -> None:
    response = admin_browser.get(path, follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (303, "/admin")


def test_logged_out_it_leads_to_the_login_page(admin_browser: TestClient) -> None:
    admin_browser.cookies.clear()

    response = admin_browser.get("/")

    assert (response.status_code, str(response.url)) == (200, "http://testserver/admin/login?next=/admin")


@pytest.mark.parametrize("path", ["/admin/static/no-such.css", "/api"])
def test_a_missing_file_or_an_api_address_stays_not_found(client: TestClient, path: str) -> None:
    assert client.get(path, follow_redirects=False).status_code == 404


# E.g. a job's number: SQLite's integers have 64 bits. As for a word instead of a number
def test_a_number_the_database_cannot_hold_is_refused(admin_browser: TestClient) -> None:
    paths = {
        (method, admin_path(route, 1, **{parameter.name: 2**63}))  # one at a time, the others fine
        for route in admin_routes()
        for parameter in route.dependant.path_params
        if parameter.field_info.annotation is int
        for method in route.methods
    }
    pages = {path: admin_browser.get(path, follow_redirects=False).status_code for method, path in paths
             if method == "GET"}
    forms = {path: post(admin_browser, path).status_code for method, path in paths if method == "POST"}

    assert pages and pages == dict.fromkeys(pages, 303)
    assert forms and forms == dict.fromkeys(forms, 422)


def test_a_wrong_query_parameter_shows_the_error_page(admin_browser: TestClient) -> None:
    response = admin_browser.get("/admin/recovery", params={"undone": "many"})

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")


def test_a_form_sent_to_an_unknown_address_shows_the_error_page(admin_browser: TestClient) -> None:
    response = post(admin_browser, "/admin/no-such-page")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")


def test_an_unexpected_error_shows_its_trace_id(admin_browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> int:
        raise RuntimeError("a bug")

    monkeypatch.setattr(admin_browser.app.state.media, "library_size", broken)
    browser = TestClient(admin_browser.app, raise_server_exceptions=False, cookies=admin_browser.cookies)

    response = browser.get("/admin")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("text/html")
    assert "trace id in the server log" in response.text
