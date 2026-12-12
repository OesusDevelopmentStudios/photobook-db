# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A name without owner finds every owner's tag of that name; with "@owner", only that owner's."""

import pytest
from fastapi.testclient import TestClient

from ...helpers import restrict, upload_jpeg


@pytest.fixture
def heroes(client: TestClient, admin_headers: dict[str, str]) -> dict[str, int]:
    """Three items, each with another tag named hero: without owner, and two owners'."""
    return {
        tag: upload_jpeg(client, admin_headers, colour, tags=[tag])
        for tag, colour in (
            ("character:hero", "red"),
            ("character:hero@studio_a", "green"),
            ("character:hero@studio_b", "blue"),
        )
    }


def found(client: TestClient, headers: dict[str, str], query: str) -> set[int]:
    response = client.get("/api/v1/media", params={"q": query}, headers=headers)
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("character:hero", {"character:hero", "character:hero@studio_a", "character:hero@studio_b"}),
        ("character:her*", {"character:hero", "character:hero@studio_a", "character:hero@studio_b"}),
        ("character:Hero@Studio_A", {"character:hero@studio_a"}),
        ("copyright:studio_b", {"character:hero@studio_b"}),
        ("character:hero -character:hero@studio_a", {"character:hero", "character:hero@studio_b"}),
    ],
)
def test_finds_the_tags_of_any_owner_or_of_one(
    client: TestClient, admin_headers: dict[str, str], heroes: dict[str, int], query: str, expected: set[str]
) -> None:
    assert found(client, admin_headers, query) == {heroes[tag] for tag in expected}


def test_an_owner_cannot_end_in_a_wildcard(client: TestClient, admin_headers: dict[str, str]) -> None:
    response = client.get("/api/v1/media", params={"q": "hero@studio_*"}, headers=admin_headers)

    assert (response.status_code, response.json()["detail"]) == (400, "'*' cannot be combined with an owner")


@pytest.mark.parametrize(
    ("restricted", "hidden"),
    [
        (["character:hero@studio_a"], {"character:hero@studio_a"}),
        (["character:hero"], {"character:hero", "character:hero@studio_a", "character:hero@studio_b"}),
        (["copyright:studio_b"], {"character:hero@studio_b"}),
    ],
)
def test_a_restriction_without_owner_hides_every_owners_tag(
    client: TestClient,
    user_headers: dict[str, str],
    heroes: dict[str, int],
    restricted: list[str],
    hidden: set[str],
) -> None:
    user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    restrict(client.app.state, user.id, restricted)

    assert found(client, user_headers, "") == {heroes[tag] for tag in set(heroes) - hidden}


def test_a_hidden_filter_shows_again_for_a_search_naming_any_owners_tag(
    client: TestClient, user_headers: dict[str, str], heroes: dict[str, int]
) -> None:
    client.put("/api/v1/preferences", json={"hidden_filters": ["character:hero@studio_a"]}, headers=user_headers)

    def effective_query(query: str) -> str:
        return client.get("/api/v1/media", params={"q": query}, headers=user_headers).json()["effective_query"]

    assert heroes["character:hero@studio_a"] not in found(client, user_headers, "")
    assert effective_query("character:hero") == "character:hero"  # names it too: the filter steps aside
    assert effective_query("character:hero@studio_b") == "character:hero@studio_b -character:hero@studio_a"


def test_a_restricted_owners_tag_cannot_be_given_but_another_owners_can(
    client: TestClient, user_headers: dict[str, str], heroes: dict[str, int]
) -> None:
    user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    restrict(client.app.state, user.id, ["character:hero@studio_a"])
    media_id = heroes["character:hero"]

    def give(tag: str) -> int:
        body = {"media_ids": [media_id], "add_tags": [tag], "remove_tags": []}
        return client.post("/api/v1/media/bulk-tags", json=body, headers=user_headers).status_code

    assert give("character:hero@studio_a") == 422
    assert give("character:hero@studio_b") == 200
