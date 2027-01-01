# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest
from fastapi.testclient import TestClient

from ...helpers import change_tags, jpeg_bytes, link_media, media_id_of, upload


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

    linked = link_media(client, user_headers, *item_ids)
    assert linked.status_code == 200
    assert [item["id"] for item in linked.json()["variants"]] == [red, green, blue]
    assert "general:red" in linked.json()["variants"][0]["tags"]
    assert "general:red" not in linked.json()["variants"][1]["tags"]

    path = f"/api/v1/media/{linked.json()['id']}/order"
    ordered = client.post(path, json={"item_ids": [blue, red, green]}, headers=user_headers)
    assert (ordered.status_code, ordered.content) == (204, b"")
    assert variants(client, user_headers, green) == [blue, red, green]

    unlinked = client.post(f"/api/v1/items/{blue}/unlink", headers=user_headers)
    assert (unlinked.status_code, unlinked.content) == (204, b"")
    assert variants(client, user_headers, green) == [red, green]
    assert variants(client, user_headers, blue) == [blue]

    outdated = client.post(path, json={"item_ids": [green, red, blue]}, headers=user_headers)
    assert (outdated.status_code, outdated.json()["code"]) == (409, "variants_changed")


@pytest.mark.parametrize("count", [0, 1, 1001])
def test_refuses_too_few_or_too_many(client: TestClient, user_headers: dict[str, str], count: int) -> None:
    body = {"media_ids": list(range(1, count + 1))}
    assert client.post("/api/v1/media/link", json=body, headers=user_headers).status_code == 422


def test_refuses_the_same_media_twice(client: TestClient, user_headers: dict[str, str], item_ids: list[int]) -> None:
    response = link_media(client, user_headers, item_ids[0], item_ids[0])
    assert (response.status_code, response.json()["code"]) == (422, "validation_error")
    assert response.json()["errors"][0]["field"] == "body.media_ids"


def test_tells_what_differs(client: TestClient, user_headers: dict[str, str], item_ids: list[int]) -> None:
    red, green, _blue = item_ids
    for item_id, tags in ((red, ["author:sample_artist", "category:photo"]), (green, ["author:other_artist"])):
        assert change_tags(client, user_headers, item_id, tags).status_code == 200

    response = link_media(client, user_headers, red, green)

    assert (response.status_code, response.json()["code"]) == (409, "variants_differ")
    assert response.json()["namespaces"] == ["author"]  # the green one has no category, so would take the other's
    assert variants(client, user_headers, red) == [red]


def test_tags_go_to_the_variants_if_asked(
    client: TestClient, user_headers: dict[str, str], item_ids: list[int]
) -> None:
    red, green, blue = item_ids
    link_media(client, user_headers, red, green)

    def change(tag: str, **options: bool) -> dict[int, bool]:
        """Which items the response has, and whether they have the tag"""
        body = {"item_ids": [blue, green], "add_tags": [tag], **options}
        items = client.post("/api/v1/items/bulk-tags", json=body, headers=user_headers).json()["items"]
        return {item["id"]: f"general:{tag}" in item["tags"] for item in items}

    assert change("beach") == {blue: True, green: True}
    assert change("summer", include_variants=True) == {blue: True, green: True, red: True}
    assert "general:beach" not in client.get(f"/api/v1/items/{red}", headers=user_headers).json()["tags"]


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("POST", "media/link", {"media_ids": [1, 2]}),
        ("GET", "media/1", None),
        ("POST", "media/1/order", {"item_ids": [1]}),
        ("DELETE", "items/1", None),
        ("POST", "items/1/unlink", None),
    ],
)
def test_needs_a_login(client: TestClient, method: str, path: str, body: dict[str, list[int]] | None) -> None:
    assert client.request(method, f"/api/v1/{path}", json=body).status_code == 401
