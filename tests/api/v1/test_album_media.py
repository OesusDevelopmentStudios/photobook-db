# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from photobook_db.db.models import album_media
from photobook_db.services.auth import Role

from ...helpers import PASSWORD, album_id, album_link, album_path, media_id_of, restrict, shown_ids, upload_jpeg


def added_to_album(client: TestClient, media_id: int, album: str, when: datetime) -> None:
    """As if the image had been added to the album at `when`."""
    with client.app.state.database.session() as session:
        session.execute(update(album_media).where(album_link(album, media_id)).values(added_at=when))
        session.commit()


@pytest.fixture
def trip(client: TestClient, admin_headers: dict[str, str]) -> dict[str, int]:
    """An album "trip" of lake.jpg, hills.jpg and beach.jpg, in that order; city.jpg is elsewhere. The times they were
    added are older than their order says, as after an upgrade from 0.2: the order no longer follows them."""
    ids = {
        "lake": upload_jpeg(client, admin_headers, "blue", ["album:trip", "summer"], "lake.jpg"),
        "hills": upload_jpeg(client, admin_headers, "green", ["album:trip"], "hills.jpg"),
        "beach": upload_jpeg(client, admin_headers, "yellow", ["album:trip", "summer"], "beach.jpg"),
        "city": upload_jpeg(client, admin_headers, "grey", ["album:holiday", "summer"], "city.jpg"),
    }
    added_to_album(client, ids["hills"], "trip", datetime(2025, 1, 1))
    added_to_album(client, ids["lake"], "trip", datetime(2025, 2, 1))
    added_to_album(client, ids["beach"], "trip", datetime(2025, 2, 1))
    return ids


def found(client: TestClient, headers: dict[str, str], **params: object) -> list[int]:
    """album: its tag"""
    if "album" in params:
        params["album"] = album_id(client.app.state.database, params["album"])

    return shown_ids(client.get("/api/v1/media", params=params, headers=headers).json())


def test_finds_only_the_albums_media(client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]) -> None:
    assert set(found(client, admin_headers, album="trip")) == {trip["lake"], trip["hills"], trip["beach"]}
    assert set(found(client, admin_headers, album="trip", q="summer")) == {trip["lake"], trip["beach"]}
    assert found(client, admin_headers, album="nowhere") == []


def test_counts_the_albums_media(client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]) -> None:
    params = {"album": album_id(client.app.state.database, "trip"), "q": "summer"}
    response = client.get("/api/v1/media", params=params, headers=admin_headers)

    assert response.json()["total"] == 2


def test_album_order_is_the_order_they_went_into_it(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    in_order = [trip["lake"], trip["hills"], trip["beach"]]

    assert found(client, admin_headers, album="trip", sort="album") == in_order
    assert found(client, admin_headers, album="trip", sort="album", order="desc") == in_order  # order does not apply


def test_pages_through_an_album_in_its_order(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    pages: list[list[int]] = []
    cursor = None
    while len(pages) < 10:  # a cursor that never ends fails instead of hanging
        trip_id = album_id(client.app.state.database, "trip")
        params = {"album": trip_id, "sort": "album", "limit": 1} | ({} if cursor is None else {"cursor": cursor})
        body = client.get("/api/v1/media", params=params, headers=admin_headers).json()
        pages.append(shown_ids(body))
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert pages == [[trip["lake"]], [trip["hills"]], [trip["beach"]]]


@pytest.mark.parametrize(
    ("params", "field"),
    [({"sort": "album"}, "query.sort"), ({"album": 1, "sort": "album", "cursor": "broken"}, "query.cursor")],
    ids=["no album", "damaged cursor"],
)
def test_album_order_needs_an_album_and_its_own_cursor(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int], params: dict[str, str], field: str
) -> None:
    response = client.get("/api/v1/media", params=params, headers=admin_headers)

    assert (response.status_code, response.json()["errors"][0]["field"]) == (422, field)


def test_a_restricted_item_stays_out_of_its_album(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    client.app.state.auth.create_user("restricted_user", PASSWORD, Role.USER)
    restricted_user = next(user for user in client.app.state.auth.list_users() if user.username == "restricted_user")
    restrict(client.app.state, restricted_user.id, ["general:summer"])
    login = {"username": "restricted_user", "password": PASSWORD, "device_name": "t"}
    restricted = {"Authorization": f"Bearer {client.post('/api/v1/auth/tokens', json=login).json()['token']}"}

    assert found(client, restricted, album="trip", sort="album") == [trip["hills"]]


def albums(client: TestClient, headers: dict[str, str]) -> list[tuple[str, int, int, str]]:
    items = client.get("/api/v1/albums", headers=headers).json()["items"]
    return [(item["tag"], item["media_count"], item["cover"]["id"], item["last_changed_at"]) for item in items]


def test_lists_the_albums_most_recently_changed_first(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    holiday, trip_album = albums(client, admin_headers)

    assert holiday[:3] == ("holiday", 1, trip["city"])  # added just now
    assert trip_album == ("trip", 3, trip["lake"], "2025-02-01T00:00:00Z")  # its first image is the cover
    cover = client.get("/api/v1/albums", headers=admin_headers).json()["items"][1]["cover"]
    assert cover == {"id": trip["lake"], "thumbnail": f"/api/v1/items/{trip['lake']}/thumbnail"}


def test_moves_within_an_album_and_reads_it_back(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    beach, lake = (media_id_of(client.app.state.database, trip[name]) for name in ("beach", "lake"))
    move = {"media_ids": [beach], "before_media_id": lake}

    response = client.post(album_path(client, "trip") + "/order", json=move, headers=admin_headers)

    assert response.status_code == 204
    assert found(client, admin_headers, album="trip", sort="album") == [trip["beach"], trip["lake"], trip["hills"]]
    cover = client.get("/api/v1/albums", headers=admin_headers).json()["items"][1]["cover"]["id"]
    assert cover == trip["beach"]  # the first one is the cover


def test_a_move_names_what_moves(client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]) -> None:
    response = client.post(
        album_path(client, "trip") + "/order", json={"media_ids": [], "before_media_id": None}, headers=admin_headers
    )

    assert response.status_code == 422


@pytest.mark.parametrize(("query", "position"), [("album:trip", 0), ("-album:*", 1), ('summer album:"Trip"', 7)])
def test_photos_are_not_searched_by_album(
    client: TestClient, admin_headers: dict[str, str], query: str, position: int
) -> None:
    """An error, as a filter that leaves out an album must not show it instead."""
    response = client.get("/api/v1/media", params={"q": query}, headers=admin_headers)

    assert (response.status_code, response.json()["code"]) == (400, "invalid_query")
    assert response.json()["position"] == position
    assert "meta:in_album" in response.json()["detail"]
