# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Finding, making and changing albums. What restricted users may see of them is in test_restrictions.py and
test_album_ratings.py; their photos' order in test_album_media.py."""

from collections.abc import Callable
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update

from photobook_db.db.models import MediaItem

from ...helpers import album_id, change_tags, upload_jpeg

Request = Callable[..., Response]


@pytest.fixture
def request_albums(client: TestClient, user_headers: dict[str, str]) -> Request:
    """As a user who is no admin: request_albums("GET", "/trip") for the album with that tag; "albums" in a
    body are tags too"""

    def send(method: str, path: str = "", body: dict[str, object] | None = None, **params: object) -> Response:
        _, *parts = path.split("/")
        if parts and parts[0] != "bulk-change":
            path = "/".join(["", str(album_id(client.app.state.database, parts[0])), *parts[1:]])
        if body is not None and "albums" in body:
            ids = [album_id(client.app.state.database, tag) for tag in body["albums"]]
            body = {**{name: value for name, value in body.items() if name != "albums"}, "album_ids": ids}

        return client.request(method, f"/api/v1/albums{path}", json=body, params=params, headers=user_headers)

    return send


@pytest.fixture
def photos(client: TestClient, admin_headers: dict[str, str]) -> dict[str, int]:
    """trip_2015: three photos from 2015 to 2019, a comic; beach, called Sunny Days: two of 2018; zoo, called Zoo: one
    of 2020"""
    tags = {
        "blue": ("trip_2015", datetime(2019, 1, 2, 12)),
        "green": ("trip_2015", datetime(2015, 7, 14, 23, 30)),
        "yellow": ("trip_2015", datetime(2015, 8, 1)),
        "red": ("beach", datetime(2018, 5, 1)),
        "grey": ("beach", datetime(2018, 5, 1)),
        "pink": ("zoo", datetime(2020, 1, 1)),
    }
    ids = {colour: upload_jpeg(client, admin_headers, colour, [f"album:{tag}"]) for colour, (tag, _) in tags.items()}
    with client.app.state.database.session() as session:
        for colour, (_, taken_at) in tags.items():
            session.execute(update(MediaItem).where(MediaItem.id == ids[colour]).values(taken_at=taken_at))
        session.commit()

    client.app.state.albums.change("trip_2015", add_tags=["category:comic", "summer"])
    client.app.state.albums.change("beach", name="Sunny Days", add_tags=["summer"])
    client.app.state.albums.change("zoo", name="Zoo")
    return ids


def test_an_album_says_all_about_itself(
    client: TestClient, admin_headers: dict[str, str], request_albums: Request, photos: dict[str, int]
) -> None:
    change_tags(client, admin_headers, photos["blue"], ["author:sample_artist"])
    album = request_albums("GET", "/trip_2015").json()

    assert album.pop("last_changed_at").endswith("Z")
    assert album == {
        "id": album_id(client.app.state.database, "trip_2015"),
        "tag": "trip_2015",
        "name": "trip 2015",
        "label": {"authors": [], "year": None, "category": None},
        "looks_like": [],
        "authors": ["sample_artist"],
        "authors_are_chosen": False,
        "rating": "public",
        "rating_is_chosen": False,
        "tags": ["category:comic", "general:summer", "meta:2015"],  # the year of its oldest photo
        "media_count": 3,
        "cover": {"id": photos["blue"], "thumbnail": f"/api/v1/media/{photos['blue']}/thumbnail"},
        "taken_from": "2015-07-14T23:30:00",
        "taken_to": "2019-01-02T12:00:00",
    }
    listed = {one["tag"]: one for one in request_albums("GET").json()["items"]}
    del listed["trip_2015"]["last_changed_at"]
    assert listed["trip_2015"] == album


@pytest.mark.parametrize(
    ("query", "tags"),
    [
        ("", {"trip_2015", "beach", "zoo"}),
        ("category:comic", {"trip_2015"}),
        ("summer", {"trip_2015", "beach"}),
        ("general:summer", {"trip_2015", "beach"}),
        ("summer -category:comic", {"beach"}),
        ("category:*", {"trip_2015"}),
        ("SUM*", {"trip_2015", "beach"}),
        ("days", set()),  # a part of a name: only in quotes
        ("zoo", set()),  # a whole name
        ("beach", set()),  # the album's own tag
        ("summer@sample_artist", set()),
        ('"NY days"', {"beach"}),  # a part of the name, with a space
        ('"DAYS"', {"beach"}),
        ('"p 2015"', {"trip_2015"}),
        ('"days sunny"', set()),
        ('"ip_20"', set()),  # the name has a space there
        ('"beach"', set()),  # the album's own tag
        ('"summer"', set()),  # a tag
        ('"sunny"*', {"beach"}),  # how the name starts
        ('"days"*', set()),
        ('-"ny days" summer', {"trip_2015"}),
        ('"zoo"|"days"', {"beach", "zoo"}),
        ('"zoo"|category:comic', {"trip_2015", "zoo"}),
        ('general:"Summer"', {"trip_2015", "beach"}),  # a tag, as it has a namespace
        ('category:"Comic"', {"trip_2015"}),
        ('category:"com"*', {"trip_2015"}),
        ('category:"sunny days"', set()),
        ("year:2015", {"trip_2015"}),
        ("meta:2015", {"trip_2015"}),
        ("meta:2019", set()),  # its newest photo's
        ("-meta:2015 summer", {"beach"}),
        ("date:2015-12-24", {"trip_2015"}),  # between its photos
        ("date:2015-07-14", {"trip_2015"}),
        ("date:2015-07-13", set()),
        ("date:2019-01-03", set()),
        ("year:2019..2020", {"trip_2015", "zoo"}),
        ("rating:public", {"trip_2015", "beach", "zoo"}),  # that of their photos
        ("rating:private", set()),
        ("rating:pub*", {"trip_2015", "beach", "zoo"}),
        ("-rating:public", set()),
    ],
)
def test_finds_albums(request_albums: Request, photos: dict[str, int], query: str, tags: set[str]) -> None:
    assert {album["tag"] for album in request_albums("GET", q=query).json()["items"]} == tags


def test_finds_an_album_by_the_rating_chosen_for_it(request_albums: Request, photos: dict[str, int]) -> None:
    assert request_albums("PATCH", "/zoo", {"rating": "private"}).status_code == 200

    assert [album["tag"] for album in request_albums("GET", q="rating:private").json()["items"]] == ["zoo"]
    others = request_albums("GET", q="-rating:private").json()["items"]
    assert {album["tag"] for album in others} == {"trip_2015", "beach"}


def test_a_broken_query_says_where(request_albums: Request) -> None:
    response = request_albums("GET", q="category:(comic")

    assert (response.status_code, response.json()["code"], response.json()["position"]) == (400, "invalid_query", 15)


@pytest.mark.parametrize(
    ("params", "tags"),
    [
        ({}, ["zoo", "beach", "trip_2015"]),
        ({"order": "asc"}, ["trip_2015", "beach", "zoo"]),
        ({"sort": "taken_at"}, ["zoo", "beach", "trip_2015"]),
        ({"sort": "taken_at", "order": "asc"}, ["trip_2015", "beach", "zoo"]),
        ({"sort": "media_count"}, ["trip_2015", "beach", "zoo"]),
        ({"sort": "media_count", "order": "asc"}, ["zoo", "beach", "trip_2015"]),
        ({"sort": "name"}, ["beach", "trip_2015", "zoo"]),  # by the name, whatever its case
        ({"sort": "name", "order": "desc"}, ["zoo", "trip_2015", "beach"]),
    ],
)
def test_sorts_albums(
    request_albums: Request, photos: dict[str, int], params: dict[str, str], tags: list[str]
) -> None:
    assert [album["tag"] for album in request_albums("GET", **params).json()["items"]] == tags


def test_makes_an_album_and_fills_it(
    client: TestClient, request_albums: Request, user_headers: dict[str, str], photos: dict[str, int]
) -> None:
    new = {"tag": "Summer Party", "name": "Party!", "rating": "private", "tags": ["category:portfolio", "Friends"]}

    response = request_albums("POST", body=new)

    assert response.status_code == 201
    album = response.json()
    assert (album["tag"], album["name"], album["rating"]) == ("summer_party", "Party!", "private")
    assert album["tags"] == ["category:portfolio", "general:friends"]
    assert (album["media_count"], album["cover"], album["taken_from"], album["taken_to"]) == (0, None, None, None)
    assert album["last_changed_at"].endswith("Z")
    assert request_albums("GET", "/summer_party").json() == album
    assert "summer_party" not in [one["tag"] for one in request_albums("GET").json()["items"]]

    body = {"media_ids": [photos["red"]], "add_tags": ["album:summer_party"]}
    client.post("/api/v1/media/bulk-tags", json=body, headers=user_headers)
    assert request_albums("GET").json()["items"][0]["name"] == "Party!"


def test_a_new_album_needs_only_a_tag(request_albums: Request) -> None:
    album = request_albums("POST", body={"tag": "summer_party"}).json()

    assert (album["name"], album["rating"], album["rating_is_chosen"], album["tags"]) == (
        "summer party", None, False, []
    )


@pytest.mark.parametrize(
    ("new", "status", "code"),
    [
        ({"tag": "Zoo"}, 409, "album_exists"),
        ({"tag": "a/b"}, 422, "invalid_tag"),
        ({"tag": "party", "name": " "}, 422, "validation_error"),
        ({"tag": "party", "rating": "nonsense"}, 422, "validation_error"),
        ({"tag": "party", "tags": ["category:nonsense"]}, 422, "invalid_tag"),
        ({"tag": "party", "tags": ["meta:2015"]}, 422, "tag_read_only"),
    ],
)
def test_a_new_album_that_will_not_do_is_not_made(
    request_albums: Request, photos: dict[str, int], new: dict[str, object], status: int, code: str
) -> None:
    response = request_albums("POST", body=new)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert request_albums("GET", "/party").status_code == 404


def test_changes_only_what_is_given(request_albums: Request, photos: dict[str, int]) -> None:
    def change(**changes: object) -> tuple[object, ...]:
        album = request_albums("PATCH", "/beach", changes).json()
        own_tags = [tag for tag in album["tags"] if tag != "meta:2018"]
        return album["name"], album["rating"], album["rating_is_chosen"], own_tags

    assert change(rating="private") == ("Sunny Days", "private", True, ["general:summer"])
    assert change(name="At sea") == ("At sea", "private", True, ["general:summer"])
    assert change(add_tags=["category:comic"], remove_tags=["summer"]) == (
        "At sea", "private", True, ["category:comic"]
    )
    assert change(rating=None) == ("At sea", "public", False, ["category:comic"])
    assert change() == ("At sea", "public", False, ["category:comic"])


def test_an_albums_year_follows_its_photos(
    client: TestClient, request_albums: Request, user_headers: dict[str, str], photos: dict[str, int]
) -> None:
    body = {"media_ids": [photos["green"], photos["yellow"]], "remove_tags": ["album:trip_2015"]}
    client.post("/api/v1/media/bulk-tags", json=body, headers=user_headers)

    assert request_albums("GET", "/trip_2015").json()["tags"] == ["category:comic", "general:summer", "meta:2019"]


def test_a_new_tag_keeps_the_photos_and_their_order(
    client: TestClient, request_albums: Request, user_headers: dict[str, str], photos: dict[str, int]
) -> None:
    response = request_albums("PATCH", "/trip_2015", {"tag": "Our Journey"})

    assert response.status_code == 200
    assert (response.json()["tag"], response.json()["name"]) == ("our_journey", "our journey")  # nobody had named it
    assert request_albums("GET", "/trip_2015").status_code == 404
    params = {"album": response.json()["id"], "sort": "album"}
    found = client.get("/api/v1/media", params=params, headers=user_headers).json()["items"]
    assert [item["id"] for item in found] == [photos["blue"], photos["green"], photos["yellow"]]


def test_a_name_given_with_a_new_tag_stays_as_given(request_albums: Request, photos: dict[str, int]) -> None:
    """Also one that looks as if made from the old tag."""
    album = request_albums("PATCH", "/trip_2015", {"tag": "journey", "name": "trip 2015"}).json()

    assert (album["tag"], album["name"]) == ("journey", "trip 2015")


def test_the_same_tag_written_otherwise_is_no_new_one(request_albums: Request, photos: dict[str, int]) -> None:
    response = request_albums("PATCH", "/trip_2015", {"tag": "Trip 2015"})

    assert (response.status_code, response.json()["tag"]) == (200, "trip_2015")


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"tag": "Zoo"}, 409, "album_exists"),
        ({"tag": "a/b"}, 422, "invalid_tag"),
        ({"tag": "journey", "name": " "}, 422, "validation_error"),
        ({"tag": "journey", "rating": "nonsense"}, 422, "validation_error"),
        ({"tag": "journey", "name": "Journey", "add_tags": ["category:nonsense"]}, 422, "invalid_tag"),
        ({"tag": "journey", "remove_tags": ["meta:2015"]}, 422, "tag_read_only"),
    ],
)
def test_a_change_that_will_not_do_changes_nothing(
    request_albums: Request, photos: dict[str, int], changes: dict[str, object], status: int, code: str
) -> None:
    before = request_albums("GET", "/beach").json()

    response = request_albums("PATCH", "/beach", changes)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert request_albums("GET", "/beach").json() == before


def test_changes_many_albums_at_once(request_albums: Request, photos: dict[str, int]) -> None:
    """Each once and in the order asked for; an empty one too."""
    request_albums("POST", "", {"tag": "empty"})

    def change(**changes: object) -> list[tuple[object, ...]]:
        body = {"albums": ["zoo", "trip_2015", "empty", "zoo"], **changes}
        response = request_albums("POST", "/bulk-change", body)
        assert response.status_code == 200
        items = response.json()["items"]
        assert items == [request_albums("GET", f"/{item['tag']}").json() for item in items]
        own_tags = [[tag for tag in item["tags"] if not tag.startswith("meta:")] for item in items]
        return [(item["tag"], item["rating"], item["rating_is_chosen"], tags) for item, tags in zip(items, own_tags)]

    beach = request_albums("GET", "/beach").json()
    assert change(rating="private", add_tags=["category:portfolio"], remove_tags=["summer"]) == [
        ("zoo", "private", True, ["category:portfolio"]),
        ("trip_2015", "private", True, ["category:portfolio"]),
        ("empty", "private", True, ["category:portfolio"]),
    ]
    assert change(add_tags=["winter"], remove_tags=["category:portfolio"]) == [
        ("zoo", "private", True, ["general:winter"]),
        ("trip_2015", "private", True, ["general:winter"]),
        ("empty", "private", True, ["general:winter"]),
    ]
    assert change(rating=None) == [
        ("zoo", "public", False, ["general:winter"]),
        ("trip_2015", "public", False, ["general:winter"]),
        ("empty", None, False, ["general:winter"]),
    ]
    assert request_albums("GET", "/beach").json() == beach


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"albums": ["beach", "nowhere"]}, 404, "not_found"),
        ({"albums": []}, 422, "validation_error"),
        ({"albums": ["beach"] * 1001}, 422, "validation_error"),
        ({"rating": "nonsense"}, 422, "validation_error"),
        ({"add_tags": ["category:nonsense"]}, 422, "invalid_tag"),
        ({"remove_tags": ["meta:2018"]}, 422, "tag_read_only"),
    ],
)
def test_a_change_of_many_that_will_not_do_changes_nothing(
    request_albums: Request, photos: dict[str, int], changes: dict[str, object], status: int, code: str
) -> None:
    before = request_albums("GET").json()

    body = {"albums": ["beach", "zoo"], "rating": "private", "add_tags": ["winter"], **changes}
    response = request_albums("POST", "/bulk-change", body)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert request_albums("GET").json() == before


def test_its_authors_can_be_chosen_and_be_automatic_again(
    client: TestClient, admin_headers: dict[str, str], request_albums: Request, photos: dict[str, int]
) -> None:
    change_tags(client, admin_headers, photos["pink"], ["author:sample_artist"])

    def authors(**changes: object) -> tuple[list[str], bool]:
        album = request_albums("PATCH", "/zoo", changes).json()
        assert request_albums("GET", "/zoo").json() == album
        return album["authors"], album["authors_are_chosen"]

    assert authors(authors=["Other Artist", "another"]) == (["another", "other_artist"], True)
    assert authors(name="The zoo") == (["another", "other_artist"], True)
    assert authors(authors=[]) == ([], True)
    assert authors(authors=None) == (["sample_artist"], False)

    made = request_albums("POST", body={"tag": "party", "authors": ["sample_artist"]}).json()
    assert (made["authors"], made["authors_are_chosen"]) == (["sample_artist"], True)
    refused = request_albums("PATCH", "/zoo", {"name": "Zoo", "authors": ["a|b"]})
    assert (refused.status_code, refused.json()["code"]) == (422, "invalid_tag")
    assert request_albums("GET", "/zoo").json()["name"] == "The zoo"


@pytest.fixture
def twins(client: TestClient, request_albums: Request, photos: dict[str, int]) -> tuple[int, int]:
    """The ids of beach and zoo, which look the same now"""
    with client.app.state.database.session() as session:
        session.execute(update(MediaItem).where(MediaItem.id == photos["pink"]).values(taken_at=datetime(2018, 3, 1)))
        session.commit()
    request_albums("PATCH", "/zoo", {"name": "sunny days"})
    return album_id(client.app.state.database, "beach"), album_id(client.app.state.database, "zoo")


def test_albums_that_look_the_same_know_of_each_other(request_albums: Request, twins: tuple[int, int]) -> None:
    beach, zoo = twins
    assert request_albums("GET", "/beach").json()["looks_like"] == [zoo]
    assert request_albums("GET", "/zoo").json()["label"] == {"authors": [], "year": 2018, "category": None}

    response = request_albums("POST", "/beach/distinct", {"other_id": zoo})

    assert response.status_code == 204
    listed = {album["id"]: album["looks_like"] for album in request_albums("GET").json()["items"]}
    assert listed[beach] == listed[zoo] == []


def test_merges_an_album_into_another(
    client: TestClient, request_albums: Request, photos: dict[str, int], user_headers: dict[str, str],
    twins: tuple[int, int],
) -> None:
    beach, zoo = twins

    merged = request_albums("POST", "/beach/merge", {"other_id": zoo})

    assert merged.status_code == 200
    assert merged.json() == request_albums("GET", "/beach").json()
    assert (merged.json()["name"], merged.json()["media_count"], merged.json()["looks_like"]) == ("Sunny Days", 3, [])
    found = client.get("/api/v1/media", params={"album": beach, "sort": "album"}, headers=user_headers).json()["items"]
    assert [item["id"] for item in found] == [photos["red"], photos["grey"], photos["pink"]]
    assert zoo not in [album["id"] for album in request_albums("GET").json()["items"]]


@pytest.mark.parametrize("action", ["merge", "distinct"])
def test_it_takes_two_albums(request_albums: Request, twins: tuple[int, int], action: str) -> None:
    for other, status, code in ((twins[0], 422, "validation_error"), (999_999, 404, "not_found")):
        response = request_albums("POST", f"/beach/{action}", {"other_id": other})
        assert (response.status_code, response.json()["code"]) == (status, code)


def test_an_unknown_album_is_not_found(request_albums: Request) -> None:
    assert request_albums("GET", "/nowhere").status_code == 404
    assert request_albums("PATCH", "/nowhere", {"name": "Somewhere"}).status_code == 404


@pytest.mark.parametrize(
    ("params", "tags"),
    [
        ({}, ["general:summer", "category:comic", "meta:2015", "meta:2018", "meta:2020"]),
        ({"prefix": "20"}, ["meta:2015", "meta:2018", "meta:2020"]),
        ({"limit": 1}, ["general:summer"]),
        ({"prefix": "Co"}, ["category:comic"]),
        ({"prefix": "category:"}, ["category:comic"]),
        ({"prefix": "category:sum"}, []),
        ({"prefix": "general:sum"}, ["general:summer"]),
        ({"prefix": "omic"}, []),
    ],
)
def test_suggests_album_tags(
    client: TestClient, user_headers: dict[str, str], photos: dict[str, int], params: dict[str, object], tags: list[str]
) -> None:
    items = client.get("/api/v1/album-tags", params=params, headers=user_headers).json()["items"]

    assert [item["tag"] for item in items] == tags
    assert all(item["album_count"] == (2 if item["tag"] == "general:summer" else 1) for item in items)


@pytest.mark.parametrize(
    ("prefix", "counts"),
    [
        ("author:", {"author:sample_artist": 2, "author:other_artist": 1}),
        ("Sam", {"author:sample_artist": 2}),
        ("rating:", {"rating:public": 3}),
        ("category:", {"category:comic": 1}),
    ],
)
def test_suggests_authors_and_ratings_for_a_search_only(
    client: TestClient, admin_headers: dict[str, str], photos: dict[str, int], prefix: str, counts: dict[str, int]
) -> None:
    for colour, author in {"blue": "sample_artist", "green": "other_artist", "red": "sample_artist"}.items():
        assert change_tags(client, admin_headers, photos[colour], [f"author:{author}"]).status_code == 200

    def suggested(**params: object) -> dict[str, int]:
        items = client.get("/api/v1/album-tags", params={"prefix": prefix, **params}, headers=admin_headers)
        return {item["tag"]: item["album_count"] for item in items.json()["items"]}

    assert suggested(for_search=True) == counts
    assert suggested() == (counts if prefix == "category:" else {})


def test_lists_the_album_namespaces(client: TestClient, user_headers: dict[str, str]) -> None:
    items = client.get("/api/v1/album-namespaces", headers=user_headers).json()["items"]

    assert [item["name"] for item in items] == ["category", "general", "meta", "copyright"]
    assert items[0] == {
        "name": "category",
        "single_value": True,
        "is_builtin": True,
        "user_editable": True,
        "allowed_values": ["comic", "friends_and_family", "portfolio"],
    }
    assert items[1]["allowed_values"] is None


@pytest.mark.parametrize("path", ["albums", "albums/trip", "album-tags", "album-namespaces"])
def test_needs_a_token(client: TestClient, path: str) -> None:
    assert client.get(f"/api/v1/{path}").status_code == 401
