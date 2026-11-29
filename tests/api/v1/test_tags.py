# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from photobook_db.services.auth import Role

PASSWORD = "correct horse battery"


@pytest.fixture
def user_headers(client: TestClient) -> dict[str, str]:
    client.app.state.auth.create_user("restricted_user", PASSWORD, Role.USER)
    response = client.post(
        "/api/v1/auth/tokens", json={"username": "restricted_user", "password": PASSWORD, "device_name": "t"}
    )
    return {"Authorization": f"Bearer {response.json()['token']}"}


def test_tags_need_a_login(client: TestClient) -> None:
    assert client.get("/api/v1/tags").status_code == 401


def test_returns_items_with_tag_and_count(client: TestClient, user_headers: dict[str, str]) -> None:
    with client.app.state.database.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO tag (namespace_id, name) SELECT id, 'summer' FROM namespace WHERE name = 'general'"
        )

    response = client.get("/api/v1/tags", params={"prefix": "sum"}, headers=user_headers)

    assert response.status_code == 200
    assert response.json() == {"items": [{"tag": "general:summer", "media_count": 0}], "next_cursor": None}


@pytest.mark.parametrize("limit", [0, 101])
def test_limit_must_be_between_1_and_100(client: TestClient, user_headers: dict[str, str], limit: int) -> None:
    response = client.get("/api/v1/tags", params={"limit": limit}, headers=user_headers)

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "query.limit"


def general_tag_pages(client: TestClient, headers: dict[str, str], limit: int) -> list[list[tuple[str, int]]]:
    """Every page of the general tags, as (tag, count); stops after 10, so a cursor that never ends fails."""
    pages: list[list[tuple[str, int]]] = []
    cursor = None
    while len(pages) < 10:
        params = {"namespace": "general", "limit": limit} | ({} if cursor is None else {"cursor": cursor})
        body = client.get("/api/v1/tags", params=params, headers=headers).json()
        pages.append([(item["tag"], item["media_count"]) for item in body["items"]])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    return pages


def test_pages_through_a_namespace(client: TestClient, user_headers: dict[str, str]) -> None:
    with client.app.state.database.engine.begin() as connection:
        for name in ("harbour", "hills", "lake", "market", "station"):
            connection.exec_driver_sql(
                f"INSERT INTO tag (namespace_id, name) SELECT id, '{name}' FROM namespace WHERE name = 'general'"
            )

    pages = general_tag_pages(client, user_headers, limit=2)

    assert [[tag for tag, _count in page] for page in pages] == [  # the same count: by name
        ["general:harbour", "general:hills"], ["general:lake", "general:market"], ["general:station"]
    ]


def test_a_damaged_cursor_is_refused(client: TestClient, user_headers: dict[str, str]) -> None:
    response = client.get("/api/v1/tags", params={"cursor": "not a cursor"}, headers=user_headers)

    assert (response.status_code, response.json()["errors"][0]["field"]) == (422, "query.cursor")


def upload(client: TestClient, headers: dict[str, str], tags: list[str], colour: str = "teal") -> int:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), colour).save(buffer, format="JPEG")
    metadata = json.dumps({"original_filename": "beach.jpg", "tags": tags})
    files = {"file": ("beach.jpg", buffer.getvalue())}
    return client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata}).json()["id"]


def test_a_tag_nothing_has_yet_is_suggested_last(client: TestClient, user_headers: dict[str, str]) -> None:
    upload(client, user_headers, ["summer", "beach"], colour="red")
    upload(client, user_headers, ["summer"], colour="green")
    client.app.state.tag_admin.create_tag("lake")

    pages = general_tag_pages(client, user_headers, limit=1)

    assert pages == [[("general:summer", 2)], [("general:beach", 1)], [("general:lake", 0)]]
