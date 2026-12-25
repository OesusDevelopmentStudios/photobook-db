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

from photobook_db.db.models import Media

from ...helpers import PASSWORD, change_tags, delete_media, make_video, restrict, upload_jpeg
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
                taken = update(Media).where(Media.id == media_id)
                session.execute(taken.values(taken_at=datetime(year, 6, 1), imported_at=datetime(year, 7, 1)))
            session.commit()
        self.link("red", "green", "blue")

    def link(self, *colours: str) -> None:
        body = {"media_ids": [self.ids[colour] for colour in colours]}
        assert self.client.post("/api/v1/media/variants", json=body, headers=self.admin).status_code == 200

    def tag(self, colours: Iterable[str], *tags: str) -> None:
        """One after the other: an album has them in this order."""
        for colour in colours:
            assert change_tags(self.client, self.admin, self.ids[colour], tags).status_code == 200

    def colour(self, media_id: int) -> str:
        return next(colour for colour, own_id in self.ids.items() if own_id == media_id)

    def found(self, headers: dict[str, str] | None = None, **params: object) -> list[str]:
        """All pages; the total must agree."""
        params = {"sort": "taken_at", "order": "asc", **params}
        page = self._get("/api/v1/media", params, headers)
        total = page["total"]
        items = page["items"]
        while page["next_cursor"] is not None:
            page = self._get("/api/v1/media", {**params, "cursor": page["next_cursor"]}, headers)
            items += page["items"]

        assert total == len(items)
        return [self.colour(item["id"]) for item in items]

    def album(self, tag: str, headers: dict[str, str] | None = None) -> tuple[int, str, int, int]:
        """Its count, its cover, and the years it is from and to; as listed and on its own"""
        album = self._get(f"/api/v1/albums/{tag}", {}, headers)
        assert album in self._get("/api/v1/albums", {}, headers)["items"]
        years = [datetime.fromisoformat(album[key]).year for key in ("taken_from", "taken_to")]
        return album["media_count"], self.colour(album["cover"]["id"]), *years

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
    deleted = delete_media(client, library.limited, library.ids["green"])

    assert deleted.status_code == 200
    assert library.found(library.limited) == ["yellow", "blue", "grey"]
    assert library.found() == ["red", "yellow", "grey"]


def test_unlinked_ones_show_again(client: TestClient, library: Library) -> None:
    path = f"/api/v1/media/{library.ids['green']}/variants/unlink"
    assert client.post(path, headers=library.admin).status_code == 204

    assert library.found() == ["red", "yellow", "green", "grey"]


def test_an_album_shows_the_first_of_the_variants_in_it(library: Library) -> None:
    library.tag(["grey", "blue", "green"], "album:trip")

    assert library.found(album="trip", sort="album") == ["grey", "green"]
    assert library.found(album="trip", sort="album", q="cold") == ["grey", "blue"]
    assert library.album("trip") == (2, "grey", 2003, 2005)


def test_an_albums_cover_is_a_variant_it_shows(library: Library) -> None:
    library.tag(["blue", "green", "red", "yellow"], "album:trip")
    library.client.app.state.albums.change("trip", rating="public")

    assert library.album("trip") == (2, "red", 2001, 2002)
    assert library.album("trip", library.limited) == (2, "green", 2002, 2003)
    assert library.found(library.limited, album="trip", sort="album") == ["green", "yellow"]


def test_each_album_shows_its_own_variant(library: Library) -> None:
    library.tag(["blue"], "album:trip")
    library.tag(["green", "blue"], "album:holiday")

    assert library.album("trip") == (1, "blue", 2004, 2004)
    assert library.album("holiday") == (1, "green", 2003, 2003)


def test_a_variant_added_to_an_album_changes_it(library: Library) -> None:
    """Also one that does not show, as it is in the album all the same."""
    library.tag(["green"], "album:trip")
    before = library.client.get("/api/v1/albums/trip", headers=library.admin).json()["last_changed_at"]

    library.tag(["blue"], "album:trip")

    assert library.client.get("/api/v1/albums/trip", headers=library.admin).json()["last_changed_at"] > before
