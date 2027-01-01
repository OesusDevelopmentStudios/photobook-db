# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Variants show as one in searches and albums. Photos are named by their colour, taken one year after the other from
2001 on, oldest first; red, green and blue are linked in that order. The red one is private: the user "limited_user"
does not see it."""

from collections.abc import Iterable
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from photobook_db.db.models import MediaItem

from ...helpers import (
    PASSWORD, album_id, album_path, change_tags, delete_item, jpeg_bytes, link_media, make_video, media_id_of, restrict,
    upload, upload_jpeg,
)
from .conftest import token_headers

TAGS = {
    "red": ["rating:private", "warm"],
    "yellow": ["warm"],
    "green": ["summer"],
    "blue": ["summer", "cold"],
    "grey": ["cold"],
}


class Library:
    def __init__(self, client: TestClient, admin: dict[str, str], limited: dict[str, str]) -> None:
        self.client = client
        self.admin = admin
        self.limited = limited
        self.ids = {colour: upload_jpeg(client, admin, colour, tags) for colour, tags in TAGS.items()}
        with client.app.state.database.session() as session:
            for year, media_id in enumerate(self.ids.values(), start=2001):
                taken = update(MediaItem).where(MediaItem.id == media_id)
                session.execute(taken.values(taken_at=datetime(year, 6, 1), imported_at=datetime(year, 7, 1)))
            session.commit()
        self.link("red", "green", "blue")

    def link(self, *colours: str) -> None:
        """The media these are in"""
        item_ids = [self.ids[colour] for colour in colours]
        assert link_media(self.client, self.admin, *item_ids).status_code == 200

    def tag(self, colours: Iterable[str], *tags: str) -> None:
        """One after the other: an album has them in this order."""
        for colour in colours:
            assert change_tags(self.client, self.admin, self.ids[colour], tags).status_code == 200

    def colour(self, media_id: int) -> str:
        return next(colour for colour, own_id in self.ids.items() if own_id == media_id)

    def found(self, headers: dict[str, str] | None = None, **params: object) -> list[str]:
        """What is shown, over all pages; the total must agree. album: its tag"""
        if "album" in params:
            params["album"] = album_id(self.client.app.state.database, params["album"])

        params = {"sort": "taken_at", "order": "asc", **params}
        page = self._get("/api/v1/media", params, headers)
        total = page["total"]
        items = page["items"]
        while page["next_cursor"] is not None:
            page = self._get("/api/v1/media", {**params, "cursor": page["next_cursor"]}, headers)
            items += page["items"]

        assert total == len(items)
        return [self.colour(media["shown"]["id"]) for media in items]

    def album(self, tag: str, headers: dict[str, str] | None = None) -> tuple[int, str, int, int]:
        """Its count, its cover, and the years it is from and to; as listed and on its own"""
        album = self._get(album_path(self.client, tag), {}, headers)
        assert album in self._get("/api/v1/albums", {}, headers)["items"]
        years = [datetime.fromisoformat(album[key]).year for key in ("taken_from", "taken_to")]
        return album["media_count"], self.colour(album["cover"]["id"]), *years

    def media_of(self, colour: str) -> int:
        return media_id_of(self.client.app.state.database, self.ids[colour])

    def media(self, colour: str, headers: dict[str, str] | None = None) -> dict:
        return self._get(f"/api/v1/media/{self.media_of(colour)}", {}, headers)

    def variants(self, media: dict) -> list[str]:
        """The one it shows, then all it lists"""
        assert media["variant_count"] == len(media["variants"])
        return [self.colour(item["id"]) for item in [media["shown"], *media["variants"]]]

    def _get(self, path: str, params: dict[str, object], headers: dict[str, str] | None) -> dict:
        response = self.client.get(path, params=params, headers=headers or self.admin)
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture
def library(client: TestClient, admin_headers: dict[str, str]) -> Library:
    user_id = client.app.state.auth.create_user("limited_user", PASSWORD, may_delete_media=True).id
    restrict(client.app.state, user_id, ["rating:private"])
    return Library(client, admin_headers, token_headers(client, "limited_user"))


def test_only_the_first_variant_is_shown(library: Library) -> None:
    assert library.found() == ["red", "yellow", "grey"]


def test_the_first_one_the_user_may_see_stands_in(library: Library) -> None:
    assert library.found(library.limited) == ["yellow", "green", "grey"]


def test_a_search_shows_the_first_variant_it_finds(library: Library) -> None:
    assert library.found(q="summer") == ["green"]
    assert library.found(q="cold") == ["blue", "grey"]
    assert library.found(q="-warm") == ["green", "grey"]
    assert library.found(q="date:2004-06-01") == ["blue"]


def test_the_kind_counts_as_part_of_the_search(client: TestClient, library: Library) -> None:
    make_video(client, library.ids["red"])

    assert library.found(media_kind="video") == ["red"]
    assert library.found(media_kind="image") == ["yellow", "green", "grey"]


@pytest.mark.parametrize("sort", [{"sort": "taken_at"}, {"sort": "imported_at"}, {"sort": "random", "seed": 7}])
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_no_variant_comes_on_a_later_page(library: Library, sort: dict[str, object], order: str) -> None:
    library.link("yellow", "grey")

    assert sorted(library.found(**sort, order=order, limit=1)) == ["red", "yellow"]


def test_groups_do_not_mix(library: Library) -> None:
    library.link("grey", "yellow")

    assert library.found() == ["red", "grey"]


def test_a_deleted_variant_lets_the_next_one_show(client: TestClient, library: Library) -> None:
    deleted = delete_item(client, library.limited, library.ids["green"])

    assert deleted.status_code == 204
    assert library.found(library.limited) == ["yellow", "blue", "grey"]
    assert library.found() == ["red", "yellow", "grey"]


def test_unlinked_ones_show_again(client: TestClient, library: Library) -> None:
    path = f"/api/v1/items/{library.ids['green']}/unlink"
    assert client.post(path, headers=library.admin).status_code == 204

    assert library.found() == ["red", "yellow", "green", "grey"]


def test_the_one_that_shows_for_a_media(library: Library) -> None:
    """Which tile stands for its variants in a list"""
    media_id = library.media_of("green")

    assert library.found(media_id=media_id) == ["red"]
    assert library.found(media_id=media_id, q="summer") == ["green"]
    assert library.found(media_id=media_id, q="date:2002-06-01") == []
    assert library.found(media_id=media_id, album="trip") == []
    library.tag(["blue"], "album:trip")
    assert library.found(media_id=media_id, album="trip") == ["red"]


@pytest.mark.parametrize(
    ("query", "colours"),
    [
        ("meta:has_variants", ["red"]),
        ("-meta:has_variants", ["yellow", "grey"]),
        ("meta:has_*", ["red"]),
        ('meta:"Has Variants"', ["red"]),
        ("meta:(has_variants,still_image)", ["red"]),
        ("meta:*", ["red", "yellow", "grey"]),
        ("has_variants", []),  # a general tag
        ("meta:has_variants@sample_studio", []),
        ("meta:has", []),
        ("meta:has_variants cold", ["blue"]),
    ],
)
def test_finds_what_has_variants(library: Library, query: str, colours: list[str]) -> None:
    assert library.found(q=query) == colours


def test_two_are_enough_to_have_variants(library: Library) -> None:
    library.link("yellow", "grey")

    assert library.found(q="meta:has_variants") == ["red", "yellow"]
    assert library.found(q="-meta:has_variants") == []


def test_variants_the_user_does_not_see_are_no_variants(client: TestClient, library: Library) -> None:
    assert library.found(library.limited, q="meta:has_variants") == ["green"]  # with the blue one
    assert library.found(library.limited, q="-meta:has_variants") == ["yellow", "grey"]

    assert delete_item(client, library.limited, library.ids["blue"]).status_code == 204

    assert library.found(library.limited, q="meta:has_variants") == []
    assert library.found(library.limited, q="-meta:has_variants") == ["yellow", "green", "grey"]
    assert library.found(q="meta:has_variants") == ["red"]  # with the green one


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"prefix": "in_a", "for_search": True}, {"meta:in_album": 2}),
        ({"prefix": "Meta:Has", "for_search": True}, {"meta:has_variants": 1}),
        ({"prefix": "has", "namespace": "meta", "for_search": True}, {"meta:has_variants": 1}),
        ({"prefix": "has", "namespace": "general", "for_search": True}, {}),
        ({"prefix": "album", "for_search": True}, {}),
        ({"prefix": "in_a@", "for_search": True}, {}),
        ({"prefix": "in_a"}, {}),  # to add to photos: the server alone gives meta tags
        ({"prefix": "holi"}, {}),
        ({"prefix": "sample_ar"}, {}),  # authors: see GET /authors
        ({"prefix": "sample_ar", "for_search": True}, {"author:sample_artist": 4}),
        ({"prefix": "holi", "for_search": True}, {"general:holiday_mood": 1}),
        ({"prefix": "album:holi", "for_search": True}, {}),
        ({"prefix": "", "namespace": "album", "for_search": True}, {}),
    ],
)
def test_suggests_what_a_search_knows(
    client: TestClient, library: Library, params: dict[str, object], expected: dict[str, int]
) -> None:
    """An author counts all their items, as tags do; the two that only a search knows, what it shows."""
    library.tag(["red", "grey"], "album:holiday", "author:sample_artist")
    if params["prefix"] == "holi" and "for_search" in params:
        library.tag(["yellow"], "holiday_mood")

    items = client.get("/api/v1/tags", params=params, headers=library.admin).json()["items"]

    assert {item["tag"]: item["media_count"] for item in items} == expected


def test_suggests_no_variants_the_user_does_not_see(client: TestClient, library: Library) -> None:
    assert delete_item(client, library.limited, library.ids["blue"]).status_code == 204

    params = {"prefix": "meta:has_variants", "for_search": True}
    [item] = client.get("/api/v1/tags", params=params, headers=library.limited).json()["items"]

    assert item["media_count"] == 0


def test_asking_for_a_media_the_user_does_not_see_gives_nothing(client: TestClient, library: Library) -> None:
    assert library.found(library.limited, media_id=library.media_of("red")) == ["green"]
    change_tags(client, library.admin, library.ids["grey"], ["rating:private"])
    assert library.found(library.limited, media_id=library.media_of("grey")) == []
    assert library.found(library.limited, media_id=9999) == []


def test_a_media_gives_the_variants_the_user_sees(client: TestClient, library: Library) -> None:
    assert library.variants(library.media("red")) == ["red", "red", "green", "blue"]
    assert library.variants(library.media("red", library.limited)) == ["green", "green", "blue"]
    assert library.variants(library.media("grey")) == ["grey", "grey"]

    delete_item(client, library.limited, library.ids["green"])

    assert library.variants(library.media("red")) == ["red", "red", "blue"]
    assert library.variants(library.media("red", library.limited)) == ["blue", "blue"]  # nothing tells of the red one


def test_a_deleted_variant_uploaded_again_is_back_among_them(client: TestClient, library: Library) -> None:
    delete_item(client, library.limited, library.ids["green"])

    item = upload(client, library.admin, jpeg_bytes("green", (8, 8))).json()

    assert (item["id"], item["media_id"]) == (library.ids["green"], library.media_of("red"))
    assert library.variants(library.media("red")) == ["red", "red", "green", "blue"]


def test_a_search_tells_how_many_variants_the_user_sees(client: TestClient, library: Library) -> None:
    def counts(headers: dict[str, str], **params: str) -> dict[str, int]:
        items = client.get("/api/v1/media", params=params, headers=headers).json()["items"]
        return {library.colour(media["shown"]["id"]): media["variant_count"] for media in items}

    assert counts(library.admin) == {"red": 3, "yellow": 1, "grey": 1}
    assert counts(library.admin, q="summer") == {"green": 3}  # also those it does not find
    assert counts(library.limited) == {"green": 2, "yellow": 1, "grey": 1}


def test_a_media_tells_what_its_variants_share(client: TestClient, library: Library) -> None:
    """Whichever of them was given it, and the same in a list as on its own"""
    library.tag(["green"], "author:sample_artist", "author:other_artist", "category:photo")
    library.tag(["blue"], "album:trip", "album:holiday")
    albums = client.app.state.albums
    albums.change("trip", name="Summer")
    albums.change("holiday", name="beach")
    plain = {"authors": [], "year": None, "category": None}

    media = library.media("red")
    [listed] = client.get("/api/v1/media", params={"q": "cold summer"}, headers=library.admin).json()["items"]

    database = client.app.state.database
    for one in (media, listed):
        assert (one["id"], one["authors"]) == (library.media_of("red"), ["other_artist", "sample_artist"])
        assert one["category"] == "photo"
        assert one["albums"] == [
            {"id": album_id(database, "holiday"), "name": "beach", "label": plain},
            {"id": album_id(database, "trip"), "name": "Summer", "label": plain},
        ]
    assert {item["media_id"] for item in media["variants"]} == {media["id"]}

    alone = library.media("grey")
    assert (alone["authors"], alone["category"], alone["albums"]) == ([], None, [])


def test_albums_of_one_name_have_the_labels_of_the_album_list(client: TestClient, library: Library) -> None:
    """Whether both are on the page or only one is"""
    library.tag(["grey"], "author:sample_artist", "album:trip", "album:later")
    library.tag(["yellow"], "author:other_artist", "album:journey")
    for tag in ("trip", "journey"):
        client.app.state.albums.change(tag, name="Trip")
    listed = client.get("/api/v1/albums", headers=library.admin).json()["items"]
    labels = {album["id"]: album["label"] for album in listed}

    def albums_of(colour: str, headers: dict[str, str] | None = None) -> dict[str, list[str]]:
        found = library.media(colour, headers)["albums"]
        if headers is None:
            assert all(album["label"] == labels[album["id"]] for album in found)
        return {album["name"]: album["label"]["authors"] for album in found}

    assert albums_of("grey") == {"Trip": ["sample_artist"], "later": []}
    assert albums_of("yellow") == {"Trip": ["other_artist"]}
    page = client.get("/api/v1/media", headers=library.admin).json()["items"]
    assert {album["id"]: album["label"] for media in page for album in media["albums"]} == labels

    client.app.state.albums.change("journey", rating="private")
    assert albums_of("grey", library.limited) == {"Trip": [], "later": []}  # a label would tell of the other one
    assert albums_of("yellow", library.limited) == {}


def test_linking_gives_the_media(client: TestClient, library: Library) -> None:
    linked = link_media(client, library.limited, library.ids["grey"], library.ids["blue"])

    assert library.variants(linked.json()) == ["grey", "grey", "green", "blue"]
    assert linked.json() == library.media("grey", library.limited)


def test_an_album_shows_the_first_variant_whichever_was_added(library: Library) -> None:
    library.tag(["grey", "blue"], "album:trip")

    assert library.found(album="trip", sort="album") == ["grey", "red"]
    assert library.found(album="trip", sort="album", q="summer") == ["green"]
    assert library.found(album="trip", sort="album", q="cold") == ["grey", "blue"]
    assert library.found(q="meta:in_album") == ["red", "grey"]
    assert library.album("trip") == (2, "grey", 2001, 2005)


def test_an_albums_cover_is_a_variant_it_shows(library: Library) -> None:
    library.tag(["blue", "green", "red", "yellow"], "album:trip")
    library.client.app.state.albums.change("trip", rating="public")

    assert library.album("trip") == (2, "red", 2001, 2002)
    assert library.album("trip", library.limited) == (2, "green", 2002, 2003)
    assert library.found(library.limited, album="trip", sort="album") == ["green", "yellow"]
