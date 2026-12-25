# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest
from fastapi.testclient import TestClient

from ...helpers import jpeg_bytes, upload


@pytest.fixture
def media_ids(client: TestClient, user_headers: dict[str, str]) -> list[int]:
    return [
        upload(client, user_headers, jpeg_bytes(colour), tags=[colour]).json()["id"]
        for colour in ("red", "green", "blue")
    ]


def variants(client: TestClient, headers: dict[str, str], media_id: int) -> list[int]:
    response = client.get(f"/api/v1/media/{media_id}/variants", headers=headers)
    assert response.status_code == 200
    return [item["id"] for item in response.json()["items"]]


def test_link_order_and_unlink(client: TestClient, user_headers: dict[str, str], media_ids: list[int]) -> None:
    red, green, blue = media_ids
    assert variants(client, user_headers, red) == []

    linked = client.post("/api/v1/media/variants", json={"media_ids": media_ids}, headers=user_headers)
    assert linked.status_code == 200
    assert [item["id"] for item in linked.json()["items"]] == [red, green, blue]
    assert "general:red" in linked.json()["items"][0]["tags"]
    assert "general:red" not in linked.json()["items"][1]["tags"]

    first = client.post(f"/api/v1/media/{blue}/variants/first", headers=user_headers)
    assert first.status_code == 200
    assert [item["id"] for item in first.json()["items"]] == [blue, red, green]
    assert variants(client, user_headers, green) == [blue, red, green]

    unlinked = client.post(f"/api/v1/media/{blue}/variants/unlink", headers=user_headers)
    assert (unlinked.status_code, unlinked.content) == (204, b"")
    assert variants(client, user_headers, green) == [red, green]
    assert variants(client, user_headers, blue) == []


@pytest.mark.parametrize("count", [0, 1, 1001])
def test_refuses_too_few_or_too_many(client: TestClient, user_headers: dict[str, str], count: int) -> None:
    body = {"media_ids": list(range(1, count + 1))}
    assert client.post("/api/v1/media/variants", json=body, headers=user_headers).status_code == 422


def test_refuses_the_same_item_twice(client: TestClient, user_headers: dict[str, str], media_ids: list[int]) -> None:
    body = {"media_ids": [media_ids[0]] * 2}
    response = client.post("/api/v1/media/variants", json=body, headers=user_headers)
    assert (response.status_code, response.json()["code"]) == (422, "validation_error")


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "variants"), ("GET", "1/variants"), ("POST", "1/variants/first"), ("POST", "1/variants/unlink")],
)
def test_needs_a_login(client: TestClient, method: str, path: str) -> None:
    body = {"media_ids": [1, 2]} if path == "variants" else None
    assert client.request(method, f"/api/v1/media/{path}", json=body).status_code == 401
