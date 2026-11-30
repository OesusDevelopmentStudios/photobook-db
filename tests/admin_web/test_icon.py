# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from fastapi.testclient import TestClient

from photobook_db.services.auth import Role

from ..helpers import PASSWORD

ICON_URL = "/admin/static/icon.png"
ICON_LINK = f'<link rel="icon" type="image/png" href="{ICON_URL}">'


def test_icon_is_served_without_a_login_and_shown_on_every_page(client: TestClient) -> None:
    icon = client.get(ICON_URL)
    assert (icon.status_code, icon.headers["content-type"]) == (200, "image/png")
    assert icon.content.startswith(b"\x89PNG")
    assert ICON_LINK in client.get("/admin/setup").text  # only offered while no admin exists
    assert ICON_LINK in client.get("/admin/login").text

    client.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    client.post("/admin/login", data={"username": "admin_user", "password": PASSWORD})
    page = client.get("/admin").text

    assert ICON_LINK in page
    assert f'<img src="{ICON_URL}"' in page
