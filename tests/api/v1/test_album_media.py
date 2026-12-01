# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from photobook_db.db.models import Namespace, Tag, media_tag
from photobook_db.services.auth import Role

from ...helpers import PASSWORD, jpeg_bytes


def upload(client: TestClient, headers: dict[str, str], file_name: str, colour: str, tags: list[str]) -> int:
    metadata = json.dumps({"original_filename": file_name, "tags": tags})
    files = {"file": (file_name, jpeg_bytes(colour, (8, 8)))}
    response = client.post("/api/v1/media", headers=headers, files=files, data={"metadata": metadata})
    assert response.status_code == 201
    return response.json()["id"]


def added_to_album(client: TestClient, media_id: int, album: str, when: datetime) -> None:
    """As if the image had been added to the album at `when`."""
    album_tag = select(Tag.id).join(Namespace).where(Namespace.name == "album", Tag.name == album)
    with client.app.state.database.session() as session:
        session.execute(
            update(media_tag)
            .where(media_tag.c.media_id == media_id, media_tag.c.tag_id == album_tag.scalar_subquery())
            .values(added_at=when)
        )
        session.commit()


@pytest.fixture
def trip(client: TestClient, admin_headers: dict[str, str]) -> dict[str, int]:
    """An album "trip" of lake.jpg, hills.jpg and beach.jpg, in that order; city.jpg is elsewhere. The times they were
    added are older than their order says, as after an upgrade from 0.2: the order no longer follows them."""
    ids = {
        "lake": upload(client, admin_headers, "lake.jpg", "blue", ["album:trip", "summer"]),
        "hills": upload(client, admin_headers, "hills.jpg", "green", ["album:trip"]),
        "beach": upload(client, admin_headers, "beach.jpg", "yellow", ["album:trip", "summer"]),
        "city": upload(client, admin_headers, "city.jpg", "grey", ["album:holiday", "summer"]),
    }
    added_to_album(client, ids["hills"], "trip", datetime(2025, 1, 1))
    added_to_album(client, ids["lake"], "trip", datetime(2025, 2, 1))
    added_to_album(client, ids["beach"], "trip", datetime(2025, 2, 1))
    return ids


def found(client: TestClient, headers: dict[str, str], **params: object) -> list[int]:
    return [item["id"] for item in client.get("/api/v1/media", params=params, headers=headers).json()["items"]]


def test_finds_only_the_albums_media(client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]) -> None:
    assert set(found(client, admin_headers, album="trip")) == {trip["lake"], trip["hills"], trip["beach"]}
    assert set(found(client, admin_headers, album="trip", q="summer")) == {trip["lake"], trip["beach"]}
    assert found(client, admin_headers, album="nowhere") == []


def test_counts_the_albums_media(client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]) -> None:
    response = client.get("/api/v1/media", params={"album": "trip", "q": "summer"}, headers=admin_headers)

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
        params = {"album": "trip", "sort": "album", "limit": 1} | ({} if cursor is None else {"cursor": cursor})
        body = client.get("/api/v1/media", params=params, headers=admin_headers).json()
        pages.append([item["id"] for item in body["items"]])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert pages == [[trip["lake"]], [trip["hills"]], [trip["beach"]]]


@pytest.mark.parametrize(
    ("params", "field"),
    [({"sort": "album"}, "query.sort"), ({"album": "trip", "sort": "album", "cursor": "broken"}, "query.cursor")],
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
    client.app.state.access.set_restricted_terms(restricted_user.id, ["general:summer"])
    login = {"username": "restricted_user", "password": PASSWORD, "device_name": "t"}
    restricted = {"Authorization": f"Bearer {client.post('/api/v1/auth/tokens', json=login).json()['token']}"}

    assert found(client, restricted, album="trip", sort="album") == [trip["hills"]]


def albums(client: TestClient, headers: dict[str, str], **params: object) -> list[tuple[str, int, int, str]]:
    items = client.get("/api/v1/albums", params=params, headers=headers).json()["items"]
    return [(item["name"], item["media_count"], item["cover"]["id"], item["last_changed_at"]) for item in items]


def test_lists_the_albums_most_recently_changed_first(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    holiday, trip_album = albums(client, admin_headers)

    assert holiday[:3] == ("holiday", 1, trip["city"])  # added just now
    assert trip_album == ("trip", 3, trip["lake"], "2025-02-01T00:00:00Z")  # its first image is the cover
    cover = client.get("/api/v1/albums", headers=admin_headers).json()["items"][1]["cover"]
    assert cover == {"id": trip["lake"], "thumbnail": f"/api/v1/media/{trip['lake']}/thumbnail"}


def test_leaves_out_albums_with_hidden_media_unless_asked(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    client.put("/api/v1/preferences", json={"hidden_filters": ["album:holiday"]}, headers=admin_headers)

    assert [album[0] for album in albums(client, admin_headers)] == ["trip"]
    assert [album[0] for album in albums(client, admin_headers, include_hidden=True)] == ["holiday", "trip"]


def test_an_album_with_one_hidden_item_is_left_out_whole(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    client.put("/api/v1/preferences", json={"hidden_filters": ["general:summer"]}, headers=admin_headers)

    assert albums(client, admin_headers) == []  # lake and beach in trip, city in holiday
    assert [album[1] for album in albums(client, admin_headers, include_hidden=True)] == [1, 3]  # all of them counted


def test_moves_within_an_album_and_reads_it_back(
    client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    move = {"media_ids": [trip["beach"]], "before_media_id": trip["lake"]}

    response = client.post("/api/v1/albums/trip/order", json=move, headers=admin_headers)

    assert response.status_code == 204
    assert found(client, admin_headers, album="trip", sort="album") == [trip["beach"], trip["lake"], trip["hills"]]
    cover = client.get("/api/v1/albums", headers=admin_headers).json()["items"][1]["cover"]["id"]
    assert cover == trip["beach"]  # the first one is the cover


def test_a_move_names_what_moves(client: TestClient, admin_headers: dict[str, str], trip: dict[str, int]) -> None:
    response = client.post(
        "/api/v1/albums/trip/order", json={"media_ids": [], "before_media_id": None}, headers=admin_headers
    )

    assert response.status_code == 422


def test_renames_an_album_and_keeps_its_order(
    client: TestClient, user_headers: dict[str, str], admin_headers: dict[str, str], trip: dict[str, int]
) -> None:
    response = client.post("/api/v1/albums/trip/rename", json={"name": "Summer Trip"}, headers=user_headers)

    assert (response.status_code, response.json()) == (200, {"name": "summer_trip"})  # as the tag rules write it
    in_order = [trip["lake"], trip["hills"], trip["beach"]]
    assert found(client, admin_headers, album="summer_trip", sort="album") == in_order
    assert found(client, admin_headers, album="trip") == []


@pytest.mark.parametrize(
    ("new_name", "status", "code"),
    [("holiday", 409, "album_exists"), ("Holiday", 409, "album_exists"), ("a/b", 422, "invalid_tag")],
    ids=["taken", "taken, written otherwise", "invalid"],
)
def test_refuses_a_name_that_will_not_do(
    client: TestClient, user_headers: dict[str, str], trip: dict[str, int], new_name: str, status: int, code: str
) -> None:
    response = client.post("/api/v1/albums/trip/rename", json={"name": new_name}, headers=user_headers)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert len(found(client, user_headers, album="trip")) == 3  # nothing changed


def test_an_unknown_album_is_not_found(client: TestClient, user_headers: dict[str, str]) -> None:
    response = client.post("/api/v1/albums/nowhere/rename", json={"name": "x"}, headers=user_headers)

    assert response.status_code == 404
