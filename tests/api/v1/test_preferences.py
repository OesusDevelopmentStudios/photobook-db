# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import json

from fastapi.testclient import TestClient


from ...helpers import jpeg_bytes


def upload(client: TestClient, headers: dict[str, str], colour: str, tags: list[str]) -> int:
    metadata = json.dumps({"original_filename": f"{colour}.jpg", "tags": tags})
    files = {"file": ("a.jpg", jpeg_bytes(colour, (8, 8)))}
    response = client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata})
    return response.json()["id"]


def test_preferences_need_a_login(client: TestClient) -> None:
    assert client.get("/api/v1/preferences").status_code == 401
    assert client.put("/api/v1/preferences", json={"hidden_filters": []}).status_code == 401


def test_stores_and_returns_hidden_filters(client: TestClient, user_headers: dict[str, str]) -> None:
    assert client.get("/api/v1/preferences", headers=user_headers).json() == {"hidden_filters": []}

    response = client.put("/api/v1/preferences", json={"hidden_filters": ["rating:private"]}, headers=user_headers)

    assert response.status_code == 200
    assert client.get("/api/v1/preferences", headers=user_headers).json() == {"hidden_filters": ["rating:private"]}


def test_invalid_filter_is_named(client: TestClient, user_headers: dict[str, str]) -> None:
    response = client.put("/api/v1/preferences", json={"hidden_filters": ["rating:public", "(a"]}, headers=user_headers)

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "body.hidden_filters.1"


def test_search_hides_filtered_media_by_default(client: TestClient, user_headers: dict[str, str]) -> None:
    shown = upload(client, user_headers, "green", ["rating:public"])
    hidden = upload(client, user_headers, "red", ["rating:private"])
    client.put("/api/v1/preferences", json={"hidden_filters": ["rating:private"]}, headers=user_headers)

    def found(params: dict[str, object]) -> tuple[set[int], str]:
        body = client.get("/api/v1/media", params=params, headers=user_headers).json()
        return {item["id"] for item in body["items"]}, body["effective_query"]

    assert found({}) == ({shown}, "-rating:private")
    assert found({"include_hidden": True}) == ({shown, hidden}, "")
    assert found({"q": "rating:private"}) == ({hidden}, "rating:private")
