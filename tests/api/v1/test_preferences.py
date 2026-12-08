# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios


from fastapi.testclient import TestClient


from ...helpers import upload_jpeg


def test_stores_and_returns_hidden_filters(client: TestClient, user_headers: dict[str, str]) -> None:
    assert client.get("/api/v1/preferences", headers=user_headers).json() == {"hidden_filters": []}

    response = client.put("/api/v1/preferences", json={"hidden_filters": ["rating:private"]}, headers=user_headers)

    assert response.status_code == 200
    assert client.get("/api/v1/preferences", headers=user_headers).json() == {"hidden_filters": ["rating:private"]}


def test_search_hides_filtered_media_by_default(client: TestClient, user_headers: dict[str, str]) -> None:
    shown = upload_jpeg(client, user_headers, "green", ["rating:public"])
    hidden = upload_jpeg(client, user_headers, "red", ["rating:private"])
    client.put("/api/v1/preferences", json={"hidden_filters": ["rating:private"]}, headers=user_headers)

    def found(params: dict[str, object]) -> tuple[set[int], str]:
        body = client.get("/api/v1/media", params=params, headers=user_headers).json()
        return {item["id"] for item in body["items"]}, body["effective_query"]

    assert found({}) == ({shown}, "-rating:private")
    assert found({"include_hidden": True}) == ({shown, hidden}, "")
    assert found({"q": "rating:private"}) == ({hidden}, "rating:private")
