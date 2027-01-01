# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album above a user's highest rating does not exist for them, while its photos they may see do."""

from dataclasses import dataclass
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update

from photobook_db.db.models import MediaItem
from photobook_db.services.auth import Role, UserLimits

from ...helpers import (
    PASSWORD, album_id, change_tags, delete_item, jpeg_bytes, media_id_of, shown_ids, upload, upload_jpeg,
)
from .conftest import log_in, token_headers


@dataclass(frozen=True)
class Setup:
    client: TestClient
    admin: dict[str, str]
    kid: dict[str, str]  # sees up to public
    beach: int  # public, in the open album and in the hidden one
    lake: int  # public, in no album
    private: int  # makes "surprise" an album the kid must not know of

    def album_id(self, tag: str) -> int:
        return album_id(self.client.app.state.database, tag)

    def album(self, tag: str, user: dict[str, str] | None = None) -> dict[str, object]:
        return self.get(f"/albums/{self.album_id(tag)}", user).json()

    def get(self, path: str, user: dict[str, str] | None = None, **params: object) -> Response:
        return self.client.get(f"/api/v1{path}", params=params, headers=user or self.kid)

    def found(self, user: dict[str, str] | None = None, **params: object) -> set[int]:
        body = self.get("/media", user, **params).json()
        assert body["total"] == len(body["items"])
        return set(shown_ids(body))

    def change(self, user: dict[str, str], media_id: int, add: list[str], remove: list[str] | None = None) -> Response:
        return change_tags(self.client, user, media_id, add, remove or [])

    def tags(self, media_id: int) -> list[str]:
        return self.get(f"/items/{media_id}", self.admin).json()["tags"]

    def albums(self, item_id: int, user: dict[str, str] | None = None) -> list[str]:
        """The names of those the item's media is in, as the user is told"""
        media_id = media_id_of(self.client.app.state.database, item_id)
        return [album["name"] for album in self.get(f"/media/{media_id}", user).json()["albums"]]


@pytest.fixture
def setup(client: TestClient) -> Setup:
    admin = log_in(client, "admin_user", Role.ADMIN)
    client.app.state.auth.create_user("kid", PASSWORD, limits=UserLimits((), "public"))
    return Setup(
        client,
        admin,
        token_headers(client, "kid"),
        upload_jpeg(client, admin, "yellow", ["album:holiday", "album:surprise", "beach"]),
        upload_jpeg(client, admin, "blue", ["lake"]),
        upload_jpeg(client, admin, "red", ["album:surprise", "rating:private"]),
    )


def delete(setup: Setup, media_id: int) -> None:
    editor = log_in(setup.client, "editor", may_delete_media=True)
    assert delete_item(setup.client, editor, media_id).status_code == 204


def test_it_is_not_listed(setup: Setup) -> None:
    def names(user: dict[str, str]) -> set[str]:
        return {album["tag"] for album in setup.get("/albums", user).json()["items"]}

    assert names(setup.admin) == {"holiday", "surprise"}
    assert names(setup.kid) == {"holiday"}


def test_its_photos_show_without_it(setup: Setup) -> None:
    assert setup.found() == {setup.beach, setup.lake}
    assert setup.albums(setup.beach, setup.admin) == ["holiday", "surprise"]
    assert setup.albums(setup.beach) == ["holiday"]

    [listed] = [media for media in setup.get("/media").json()["items"] if media["shown"]["id"] == setup.beach]
    on_its_own = setup.get(f"/media/{listed['id']}").json()
    for media in (listed, on_its_own):
        assert [album["id"] for album in media["albums"]] == [setup.album_id("holiday")]
        assert "surprise" not in str(media)


def test_no_search_tells_of_it(setup: Setup) -> None:
    """Each finds what it would without such an album."""
    everything = {setup.beach, setup.lake}
    assert setup.found(q="meta:in_album") == {setup.beach}  # in holiday
    setup.change(setup.admin, setup.beach, [], ["album:holiday"])
    assert setup.found(q="meta:in_album") == set() and setup.found(q="-meta:in_album") == everything
    assert setup.found(album=setup.album_id("surprise"), sort="album") == set()
    assert setup.found(setup.admin, q="meta:in_album") == {setup.beach, setup.private}


def test_neither_suggestions_nor_counts_tell_of_it(setup: Setup) -> None:
    assert setup.get("/tags", prefix="surprise").json()["items"] == []
    setup.change(setup.admin, setup.beach, [], ["album:holiday"])
    [in_album] = setup.get("/tags", prefix="meta:in_", for_search=True).json()["items"]
    assert in_album == {"tag": "meta:in_album", "media_count": 0}
    setup.change(setup.admin, setup.beach, ["album:holiday"])

    counted = [item["tag"] for item in setup.get(f"/items/{setup.beach}/tag-counts").json()["items"]]
    assert "album:holiday" in counted and "album:surprise" not in counted


def test_other_tags_can_be_changed_and_the_photo_stays_in_it(setup: Setup) -> None:
    assert setup.change(setup.kid, setup.beach, ["sunny"], ["beach"]).status_code == 200
    response = setup.change(setup.kid, setup.beach, ["author:sample_artist"], ["album:holiday"])

    assert response.status_code == 200
    assert "surprise" not in response.text
    assert "general:sunny" in setup.tags(setup.beach) and "general:beach" not in setup.tags(setup.beach)
    assert setup.albums(setup.beach, setup.admin) == ["surprise"]


def test_nothing_can_be_taken_out_of_it(setup: Setup) -> None:
    response = setup.change(setup.kid, setup.beach, ["author:sample_artist"], ["album:surprise"])

    assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert setup.albums(setup.beach, setup.admin) == ["holiday", "surprise"]


def test_nothing_can_be_put_in_it(setup: Setup) -> None:
    """As if there were no such album"""
    given = setup.change(setup.kid, setup.lake, ["album:surprise"])
    uploaded = upload(setup.client, setup.kid, jpeg_bytes("green"), tags=["album:surprise"])

    for response in (given, uploaded):
        assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert setup.albums(setup.lake, setup.admin) == []


def test_it_can_be_neither_changed_nor_guessed(setup: Setup) -> None:
    def answer(method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, str]:
        response = setup.client.request(method, f"/api/v1/albums{path}", json=body, headers=setup.kid)
        return response.status_code, response.json()["code"]

    move = {"media_ids": [media_id_of(setup.client.app.state.database, setup.beach)], "before_media_id": None}
    for method, path, body in (("GET", "", None), ("PATCH", "", {"name": "Party"}), ("POST", "/order", move)):
        for tag in ("surprise", "nowhere"):
            assert answer(method, f"/{setup.album_id(tag)}{path}", body) == (404, "not_found")
    setup.client.app.state.albums.create("strict_and_empty", rating="private")
    for tag in ("surprise", "strict_and_empty", "nowhere"):
        body = {"album_ids": [setup.album_id("holiday"), setup.album_id(tag)], "add_tags": ["party"]}
        assert answer("POST", "/bulk-change", body) == (404, "not_found")
    assert "general:party" not in setup.album("holiday")["tags"]
    for method, path in (("PATCH", f"/{setup.album_id('holiday')}"), ("POST", "")):  # not that it exists
        assert answer(method, path, {"tag": "surprise"}) == (422, "invalid_tag")


def test_it_shows_once_it_is_open_enough(setup: Setup) -> None:
    setup.client.app.state.albums.change("surprise", rating="public")

    assert setup.found(album=setup.album_id("surprise")) == {setup.beach}  # its private photo stays hidden
    [album] = [one for one in setup.get("/albums").json()["items"] if one["tag"] == "surprise"]
    assert (album["media_count"], album["cover"]["id"]) == (1, setup.beach)


def test_an_album_rated_strictly_is_hidden_though_its_photos_are_not(setup: Setup) -> None:
    setup.client.app.state.albums.change("holiday", rating="private")

    assert setup.get("/albums").json()["items"] == []
    assert setup.found() == {setup.beach, setup.lake}
    assert setup.albums(setup.beach) == []


def test_nobody_rates_an_album_out_of_their_sight(setup: Setup) -> None:
    """Nor learns which stricter ratings there are."""
    def answer(method: str, path: str, body: dict[str, object]) -> Response:
        return setup.client.request(method, f"/api/v1/albums{path}", json=body, headers=setup.kid)

    setup.client.app.state.albums.change("surprise", rating="public")
    holiday, surprise = setup.album_id("holiday"), setup.album_id("surprise")
    for response in (
        answer("PATCH", f"/{holiday}", {"rating": "private"}),
        answer("PATCH", f"/{holiday}", {"rating": "nonsense"}),
        answer("PATCH", f"/{surprise}", {"rating": None}),  # it would be as strict as its private photo
        answer("POST", "", {"tag": "party", "rating": "private"}),
        answer("POST", "/bulk-change", {"album_ids": [holiday, surprise], "rating": "private"}),
        answer("POST", "/bulk-change", {"album_ids": [holiday, surprise], "rating": None}),
    ):
        assert response.status_code == 422
        assert response.json()["errors"] == [{"field": "body.rating", "message": "One of: public"}]

    assert {album["tag"] for album in setup.get("/albums").json()["items"]} == {"holiday", "surprise"}
    assert answer("PATCH", f"/{holiday}", {"rating": "public"}).json()["rating_is_chosen"] is True
    assert answer("PATCH", f"/{holiday}", {"rating": None}).json()["rating_is_chosen"] is False


def test_nobody_merges_an_album_out_of_their_sight(setup: Setup) -> None:
    """surprise is open only by its chosen rating, so holiday would be as strict as its private photo."""
    setup.client.app.state.albums.change("surprise", rating="public")
    path = f"/api/v1/albums/{setup.album_id('holiday')}/merge"

    response = setup.client.post(path, json={"other_id": setup.album_id("surprise")}, headers=setup.kid)

    assert (response.status_code, response.json()["code"]) == (409, "album_too_strict")
    assert setup.album("holiday")["media_count"] == 1


def test_its_year_is_that_of_the_photos_the_user_sees(setup: Setup) -> None:
    """Else the year of a stricter photo would show."""
    with setup.client.app.state.database.session() as session:
        for media_id, year in ((setup.private, 2001), (setup.beach, 2015)):
            session.execute(update(MediaItem).where(MediaItem.id == media_id).values(taken_at=datetime(year, 5, 1)))
        session.commit()
    setup.client.app.state.albums.change("surprise", rating="public")

    assert setup.album("surprise")["tags"] == ["meta:2015"]
    assert setup.album("surprise", setup.admin)["tags"] == ["meta:2001"]


def test_who_emptied_an_album_can_fill_it_again(setup: Setup) -> None:
    setup.change(setup.kid, setup.beach, [], ["album:holiday"])

    assert setup.change(setup.kid, setup.lake, ["album:holiday"]).status_code == 200
    assert setup.albums(setup.lake) == ["holiday"]


def test_a_tag_of_the_same_name_is_not_hidden(setup: Setup) -> None:
    assert setup.change(setup.kid, setup.lake, ["surprise"]).status_code == 200

    assert "general:surprise" in setup.tags(setup.lake)
    assert setup.found(q="general:surprise") == {setup.lake}


def test_an_upload_brings_back_a_deleted_photo_without_telling_of_it(setup: Setup) -> None:
    delete(setup, setup.beach)

    refused = upload(setup.client, setup.kid, jpeg_bytes("yellow", (8, 8)), tags=["album:surprise"])
    assert (refused.status_code, refused.json()["code"]) == (404, "not_found")
    assert setup.found() == {setup.lake}

    brought_back = upload(setup.client, setup.kid, jpeg_bytes("yellow", (8, 8)))
    assert (brought_back.status_code, brought_back.json()["id"]) == (201, setup.beach)
    assert setup.albums(setup.beach) == ["holiday"]
    assert setup.albums(setup.beach, setup.admin) == ["holiday", "surprise"]


def test_a_deleted_photo_does_not_make_its_album_strict(setup: Setup) -> None:
    delete(setup, setup.private)

    assert setup.found(album=setup.album_id("surprise")) == {setup.beach}
