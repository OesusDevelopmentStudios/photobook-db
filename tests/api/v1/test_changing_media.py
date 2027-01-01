# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Authors, category and albums, which a photo's variants have together: changing them, giving them to an upload, and
what there is to choose from"""

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db.config import Config

from ...helpers import (
    DiskFull, album_id, change_tags, jpeg_bytes, link_media, media_id_of, restrict, upload, upload_jpeg,
)
from .conftest import log_in


class Library:
    """Photos by colour: the red one is private, and the first variant of the green one; the blue one is alone."""

    def __init__(self, client: TestClient, admin: dict[str, str], limited: dict[str, str]) -> None:
        self.client = client
        self.admin = admin
        self.limited = limited
        tags = {"red": ["rating:private", "category:photo"], "green": ["category:photo"], "blue": []}
        self.items = {colour: upload_jpeg(client, admin, colour, of_it) for colour, of_it in tags.items()}
        assert link_media(client, admin, self.items["red"], self.items["green"]).status_code == 200

    def media_id(self, colour: str) -> int:
        return media_id_of(self.client.app.state.database, self.items[colour])

    def new_album(self, name: str) -> int:
        response = self.client.post("/api/v1/albums", json={"tag": name}, headers=self.admin)
        assert response.status_code == 201
        return response.json()["id"]

    def change(self, *colours: str, user: dict[str, str] | None = None, **changes: object) -> Response:
        body = {"media_ids": [self.media_id(colour) for colour in colours], **changes}
        return self.client.post("/api/v1/media/bulk-change", json=body, headers=user or self.admin)

    def shared(self, colour: str) -> tuple[list[str], str | None, list[str]]:
        media = self.client.get(f"/api/v1/media/{self.media_id(colour)}", headers=self.admin).json()
        return media["authors"], media["category"], [album["name"] for album in media["albums"]]

    def in_album(self, number: int) -> list[int]:
        params = {"album": number, "sort": "album"}
        listed = self.client.get("/api/v1/media", params=params, headers=self.admin).json()["items"]
        return [media["id"] for media in listed]


@pytest.fixture
def library(client: TestClient) -> Library:
    admin = log_in(client, "admin_user", "admin")
    limited = log_in(client, "restricted_user")
    user = next(one for one in client.app.state.auth.list_users() if one.username == "restricted_user")
    restrict(client.app.state, user.id, ["rating:private"])
    return Library(client, admin, limited)


def test_changes_many_at_once(library: Library) -> None:
    trip = library.new_album("trip")

    response = library.change(
        "blue", "green", add_authors=["Sample Artist", "other_artist"], category="artwork", add_album_ids=[trip]
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [media["id"] for media in items] == [library.media_id("blue"), library.media_id("green")]
    assert [media["shown"]["id"] for media in items] == [library.items["blue"], library.items["red"]]
    for media in items:
        assert (media["authors"], media["category"]) == (["other_artist", "sample_artist"], "artwork")
        assert [album["id"] for album in media["albums"]] == [trip]
        assert media["shown"]["storage_path"].startswith("artwork/")
    assert library.in_album(trip) == [library.media_id("green"), library.media_id("blue")]  # as they were uploaded

    response = library.change("blue", remove_authors=["other_artist", "nobody"], remove_album_ids=[trip])
    assert response.json()["items"][0]["authors"] == ["sample_artist"]
    assert library.shared("blue") == (["sample_artist"], "artwork", [])
    assert library.shared("green") == (["other_artist", "sample_artist"], "artwork", ["trip"])


def test_what_is_left_out_stays(library: Library) -> None:
    library.change("green", add_authors=["sample_artist"])
    assert library.shared("green") == (["sample_artist"], "photo", [])

    library.change("green", category=None)
    assert library.shared("green") == (["sample_artist"], None, [])


def test_hidden_variants_follow_without_a_word(library: Library) -> None:
    response = library.change("green", user=library.limited, add_authors=["sample_artist"], category="artwork")

    [media] = response.json()["items"]
    assert (media["shown"]["id"], media["variant_count"]) == (library.items["green"], 1)
    red = library.client.get(f"/api/v1/items/{library.items['red']}", headers=library.admin).json()
    assert red["storage_path"].startswith("artwork/")


@pytest.mark.parametrize(
    "changes, status, code",
    [
        ({"category": "nonsense"}, 422, "invalid_tag"),
        ({"add_authors": ["a|b"]}, 422, "invalid_tag"),
        ({"add_authors": ["sample_artist@studio"]}, 422, "invalid_tag"),
        ({"add_album_ids": [999]}, 404, "not_found"),
        ({"remove_album_ids": [999]}, 404, "not_found"),
    ],
)
def test_a_refused_change_changes_nothing(
    library: Library, changes: dict[str, object], status: int, code: str
) -> None:
    body = {"add_authors": ["other_artist"]} | changes

    response = library.change("blue", **body)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert library.shared("blue") == ([], None, [])


def test_an_album_the_user_sees_nothing_in_is_unknown(library: Library) -> None:
    """Though its rating would let them see it"""
    secret = upload_jpeg(library.client, library.admin, "black", ["rating:private", "album:secret"])
    library.client.app.state.albums.change("secret", rating="public")
    number = album_id(library.client.app.state.database, "secret")

    assert library.change("blue", user=library.limited, add_album_ids=[number]).status_code == 404
    content = jpeg_bytes("white", (8, 8))
    metadata = {"original_filename": "white.jpg", "album_ids": [number]}
    assert upload(library.client, library.limited, content, metadata).status_code == 404
    assert library.in_album(number) == [media_id_of(library.client.app.state.database, secret)]


def test_an_upload_gets_them(library: Library) -> None:
    trip = library.new_album("trip")
    metadata = {
        "original_filename": "white.jpg",
        "authors": ["sample_artist", "other_artist"],
        "category": "photo",
        "album_ids": [trip],
        "tags": ["beach"],
    }

    item = upload(library.client, library.admin, jpeg_bytes("white", (8, 8)), metadata).json()

    assert "general:beach" in item["tags"] and not any("artist" in tag or "photo" in tag for tag in item["tags"])
    library.items["white"] = item["id"]
    assert library.shared("white") == (["other_artist", "sample_artist"], "photo", ["trip"])


def test_an_upload_that_fails_at_its_albums_leaves_no_file(
    library: Library, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_arguments: object) -> None:
        raise DiskFull

    monkeypatch.setattr(library.client.app.state.album_library, "tags_of", fail)

    with pytest.raises(DiskFull):
        upload(library.client, library.admin, jpeg_bytes("white", (8, 8)))

    assert list((config.library_dir / ".incoming").iterdir()) == []


@pytest.mark.parametrize("tag", ["author:sample_artist", "category:photo", "album:trip"])
def test_an_upload_does_not_take_them_as_tags(library: Library, tag: str) -> None:
    metadata = {"original_filename": "white.jpg", "tags": [tag]}

    response = upload(library.client, library.admin, jpeg_bytes("white", (8, 8)), metadata)

    assert (response.status_code, response.json()["code"], response.json()["tag"]) == (422, "invalid_tag", tag)


def test_suggests_authors(client: TestClient, library: Library) -> None:
    library.change("green", add_authors=["sample_artist"])
    library.change("blue", add_authors=["sample_artist", "sam_other", "another"])

    def authors(user: dict[str, str], **params: object) -> dict[str, int]:
        found = client.get("/api/v1/authors", params=params, headers=user).json()["items"]
        return {author["name"]: author["media_count"] for author in found}

    assert list(authors(library.admin).items()) == [("sample_artist", 3), ("another", 1), ("sam_other", 1)]
    assert authors(library.admin, prefix="Sam") == {"sample_artist": 3, "sam_other": 1}
    page = client.get("/api/v1/authors", params={"limit": 2}, headers=library.admin).json()
    assert authors(library.admin, cursor=page["next_cursor"]) == {"sam_other": 1}

    user = next(one for one in client.app.state.auth.list_users() if one.username == "restricted_user")
    restrict(client.app.state, user.id, ["author:sample_artist"])
    assert authors(library.limited) == {"another": 1, "sam_other": 1}


def test_lists_the_categories_a_user_may_give(client: TestClient, library: Library) -> None:
    change_tags(client, library.admin, library.items["blue"], ["category:artwork"])
    counts = [{"name": "photo", "media_count": 2}, {"name": "artwork", "media_count": 1}]
    assert client.get("/api/v1/categories", headers=library.admin).json() == {"items": counts}

    user = next(one for one in client.app.state.auth.list_users() if one.username == "restricted_user")
    restrict(client.app.state, user.id, ["category:photo"])
    assert client.get("/api/v1/categories", headers=library.limited).json() == {"items": counts[1:]}


@pytest.mark.parametrize("method, path", [("POST", "media/bulk-change"), ("GET", "authors"), ("GET", "categories")])
def test_needs_a_login(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, f"/api/v1/{path}", json={"media_ids": [1]}).status_code == 401
