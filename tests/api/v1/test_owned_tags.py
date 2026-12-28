# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A name without owner finds every owner's tag of that name; with "@owner", only that owner's."""

import pytest
from fastapi.testclient import TestClient

from ...helpers import restrict, upload_jpeg
from .conftest import log_in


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


@pytest.mark.parametrize(
    ("prefix", "tags"),
    [
        ("hero", {"character:hero", "character:hero@studio_a", "character:hero@studio_b"}),
        ("character:hero@", {"character:hero@studio_a", "character:hero@studio_b"}),
        ("hero@", {"character:hero@studio_a", "character:hero@studio_b"}),  # in any namespace
        ("character:Hero @Studio A", {"character:hero@studio_a"}),  # as typed
        ("character:hero@another", set()),
        ("character:her@", set()),  # the name is complete once '@' is typed
        ("general:hero@", set()),
        ("@studio", set()),
    ],
)
def test_suggests_the_owned_tags_there_are(
    client: TestClient, admin_headers: dict[str, str], heroes: object, prefix: str, tags: set[str]
) -> None:
    items = client.get("/api/v1/tags", params={"prefix": prefix}, headers=admin_headers).json()["items"]

    assert {item["tag"] for item in items} == tags
    assert all(item["media_count"] == 1 for item in items)


@pytest.fixture
def games(client: TestClient, admin_headers: dict[str, str]) -> dict[str, int]:
    """sample_game belongs to sample_studio: a hero of the game, one of the studio itself, and one of another studio"""
    return {
        tag: upload_jpeg(client, admin_headers, colour, tags=tags)
        for tag, colour, tags in (
            ("game", "red", ["copyright:sample_game@sample_studio", "character:hero@sample_game"]),
            ("studio", "green", ["character:hero@sample_studio"]),
            ("other", "blue", ["character:hero@studio_a"]),
        )
    }


# A search for the studio's name finds the game's tags too: the game belongs to it.
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("character:hero@sample_studio", {"game", "studio"}),
        ("character:hero@sample_game", {"game"}),
        ("copyright:sample_studio", {"game", "studio"}),
        ("copyright:sample_game", {"game"}),
        ("copyright:sample_game@sample_studio", {"game"}),
        ("character:hero -copyright:sample_studio", {"other"}),
    ],
)
def test_finds_a_games_tags_through_its_studio(
    client: TestClient, admin_headers: dict[str, str], games: dict[str, int], query: str, expected: set[str]
) -> None:
    assert found(client, admin_headers, query) == {games[name] for name in expected}


def test_a_restriction_on_the_studio_hides_the_games_tags(
    client: TestClient, user_headers: dict[str, str], games: dict[str, int]
) -> None:
    user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    restrict(client.app.state, user.id, ["copyright:sample_studio"])

    assert found(client, user_headers, "character:hero") == {games["other"]}


# In memory as in the database: what a restriction hides through the studio cannot be given, nor is it suggested.
def test_a_restriction_on_a_studios_tag_covers_its_games_tag(
    client: TestClient, user_headers: dict[str, str], games: dict[str, int]
) -> None:
    user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    restrict(client.app.state, user.id, ["character:hero@sample_studio"])
    body = {"media_ids": [games["other"]], "add_tags": ["character:hero@sample_game"], "remove_tags": []}

    response = client.post("/api/v1/media/bulk-tags", json=body, headers=user_headers)
    suggested = client.get("/api/v1/tags", params={"prefix": "character:hero"}, headers=user_headers).json()
    owners = client.get("/api/v1/tags", params={"prefix": "character:hero@"}, headers=user_headers).json()

    assert response.status_code == 422
    assert {item["tag"] for item in suggested["items"]} == {"character:hero@studio_a"}
    assert {item["tag"] for item in owners["items"]} == {"character:hero@studio_a"}


# After '@', the studio of a game too: a search for it finds the game's hero, as many photos and videos as it says.
@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("character:hero@sample_st", {"character:hero@sample_studio": 2}),
        ("character:hero@sample_g", {"character:hero@sample_game": 1}),
        ("hero@s", {"character:hero@sample_game": 1, "character:hero@sample_studio": 2, "character:hero@studio_a": 1}),
    ],
)
def test_suggests_a_games_tag_with_its_studio(
    client: TestClient, admin_headers: dict[str, str], games: dict[str, int], prefix: str, expected: dict[str, int]
) -> None:
    items = client.get("/api/v1/tags", params={"prefix": prefix}, headers=admin_headers).json()["items"]

    assert {item["tag"]: item["media_count"] for item in items} == expected


def test_pages_through_the_owned_tags_starting_so(
    client: TestClient, admin_headers: dict[str, str], games: dict[str, int]
) -> None:
    found: list[str] = []
    params: dict[str, object] = {"prefix": "hero@s", "limit": 1}
    for _page in range(10):  # a cursor that never ends fails, not hangs
        page = client.get("/api/v1/tags", params=params, headers=admin_headers).json()
        found += [item["tag"] for item in page["items"]]
        if page["next_cursor"] is None:
            break

        params["cursor"] = page["next_cursor"]

    # The most used first, then by name
    assert found == ["character:hero@sample_studio", "character:hero@sample_game", "character:hero@studio_a"]


# Counted by the photos and videos a search finds: one with both heroes once, a deleted one not at all.
def test_a_studios_suggestion_counts_each_item_once(
    client: TestClient, admin_headers: dict[str, str], games: dict[str, int]
) -> None:
    upload_jpeg(client, admin_headers, "yellow", tags=["character:hero@sample_game", "character:hero@sample_studio"])

    def count() -> int:
        items = client.get("/api/v1/tags", params={"prefix": "hero@sample_st"}, headers=admin_headers).json()["items"]
        return {item["tag"]: item["media_count"] for item in items}["character:hero@sample_studio"]

    assert count() == 3
    deleter = log_in(client, "deleter", may_delete_media=True)
    deleted = client.post("/api/v1/media/bulk-delete", json={"media_ids": [games["studio"]]}, headers=deleter)
    assert deleted.status_code == 200, deleted.text
    assert count() == 2
