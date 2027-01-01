# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest
from fastapi.testclient import TestClient

from ...helpers import jpeg_bytes, media_id_of, upload


@pytest.fixture
def item_ids(client: TestClient, user_headers: dict[str, str]) -> list[int]:
    return [
        upload(client, user_headers, jpeg_bytes(colour), tags=[colour]).json()["id"]
        for colour in ("red", "green", "blue")
    ]


def variants(client: TestClient, headers: dict[str, str], item_id: int) -> list[int]:
    """All of the item's media"""
    response = client.get(f"/api/v1/media/{media_id_of(client.app.state.database, item_id)}", headers=headers)
    assert response.status_code == 200
    return [item["id"] for item in response.json()["variants"]]


def test_link_order_and_unlink(client: TestClient, user_headers: dict[str, str], item_ids: list[int]) -> None:
    red, green, blue = item_ids
    assert variants(client, user_headers, red) == [red]

    linked = client.post("/api/v1/media/variants", json={"item_ids": item_ids}, headers=user_headers)
    assert linked.status_code == 200
    assert [item["id"] for item in linked.json()["variants"]] == [red, green, blue]
    assert "general:red" in linked.json()["variants"][0]["tags"]
    assert "general:red" not in linked.json()["variants"][1]["tags"]

    first = client.post(f"/api/v1/items/{blue}/first", headers=user_headers)
    assert (first.status_code, first.content) == (204, b"")
    assert variants(client, user_headers, green) == [blue, red, green]

    unlinked = client.post(f"/api/v1/items/{blue}/unlink", headers=user_headers)
    assert (unlinked.status_code, unlinked.content) == (204, b"")
    assert variants(client, user_headers, green) == [red, green]
    assert variants(client, user_headers, blue) == [blue]


@pytest.mark.parametrize("count", [0, 1, 1001])
def test_refuses_too_few_or_too_many(client: TestClient, user_headers: dict[str, str], count: int) -> None:
    body = {"item_ids": list(range(1, count + 1))}
    assert client.post("/api/v1/media/variants", json=body, headers=user_headers).status_code == 422


def test_refuses_the_same_item_twice(client: TestClient, user_headers: dict[str, str], item_ids: list[int]) -> None:
    body = {"item_ids": [item_ids[0]] * 2}
    response = client.post("/api/v1/media/variants", json=body, headers=user_headers)
    assert (response.status_code, response.json()["code"]) == (422, "validation_error")
    assert response.json()["errors"][0]["field"] == "body.item_ids"


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "media/variants"), ("GET", "media/1"), ("POST", "items/1/first"), ("POST", "items/1/unlink")],
)
def test_needs_a_login(client: TestClient, method: str, path: str) -> None:
    body = {"item_ids": [1, 2]} if path == "media/variants" else None
    assert client.request(method, f"/api/v1/{path}", json=body).status_code == 401
