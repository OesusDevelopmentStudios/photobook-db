# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import html
import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from photobook_db.db.models import MediaItem
from photobook_db.services.albums import AlbumNamespaceInfo, AlbumsService

from ..helpers import upload_jpeg
from .conftest import post
from .test_menu import current_section
from .test_recovery import delete, log_in_app

PATH = "/admin/album-tags"


@pytest.fixture
def albums(admin_browser: TestClient) -> AlbumsService:
    """trip and zoo are comics, and trip is tagged summer and sunny, zoo summer; empty is without tags."""
    albums = admin_browser.app.state.albums
    albums.create("trip", tags=["category:comic", "summer", "sunny"])
    albums.create("zoo", tags=["category:comic", "summer"])
    albums.create("empty")
    return albums


def namespace(albums: AlbumsService, name: str) -> AlbumNamespaceInfo | None:
    return next((one for one in albums.namespaces() if one.name == name), None)


def tags_of(albums: AlbumsService, album: str) -> list[str]:
    return [str(tag) for tag in albums.details(album).tags]


def listed(browser: TestClient, query: str = "", name: str = "general") -> list[tuple[str, int]]:
    page = browser.get(f"{PATH}/{name}/tags{query}").text
    rows = re.findall(r"<td><code>([^<]+)</code></td>\s*<td>(\d+)</td>", page)
    return [(html.unescape(tag), int(count)) for tag, count in rows]


def said(page: str, role: str) -> str:
    """The page's error (role alert) or its news (status), as one line of text"""
    [text] = re.findall(rf'<p class="\w+" role="{role}">(.*?)</p>', page, re.DOTALL)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())


def test_lists_the_namespaces_and_which_can_be_removed(admin_browser: TestClient) -> None:
    post(admin_browser, f"{PATH}/new", name="series")

    page = admin_browser.get(PATH).text

    assert re.findall(r"<td><code>(\w+):</code></td>", page) == ["category", "general", "meta", "copyright", "series"]
    assert re.findall(r'href="/admin/album-tags/(\w+)/delete"', page) == ["series"]
    assert current_section(page) == "Album Tags"
    assert "<h1>Album Tags</h1>" in page
    assert "The albums' own tags." in page and "author:sample_artist" not in page
    assert re.findall(r"<th>([^<]*)</th>", page) == ["Namespace", "Tags per album", "Kind", ""]


@pytest.mark.parametrize("ticked, single_value", [({"single_value": "true"}, True), ({}, False)])
def test_creates_a_namespace_albums_can_use(
    admin_browser: TestClient, albums: AlbumsService, ticked: dict[str, str], single_value: bool
) -> None:
    form = admin_browser.get(f"{PATH}/new").text
    assert f'action="{PATH}/new"' in form and "One tag per album" in form

    response = post(admin_browser, f"{PATH}/new", name=" Series ", **ticked)

    assert (response.status_code, response.headers["location"]) == (303, f"{PATH}?created=true")
    assert namespace(albums, "series") == AlbumNamespaceInfo("series", single_value, False, True, None)
    assert "series" not in [info.name for info in admin_browser.app.state.tags.list_namespaces()]  # not the media's
    albums.change("trip", add_tags=["series:first"])
    assert "series:first" in tags_of(albums, "trip")


@pytest.mark.parametrize(
    "name, status, message",
    [
        ("general", 409, "Namespace exists."),
        ("year", 422, "'year' is a search field"),
        ("Rating", 422, "'rating' is taken"),
        ("Author", 422, "'author' is taken"),
        ("two words", 422, "1 to 32 characters"),
    ],
)
def test_a_namespace_that_will_not_do_shows_why(
    admin_browser: TestClient, albums: AlbumsService, name: str, status: int, message: str
) -> None:
    before = albums.namespaces()

    response = post(admin_browser, f"{PATH}/new", name=name, single_value="true")

    assert response.status_code == status
    assert message in said(response.text, "alert")
    assert f'value="{name}"' in response.text and " checked>" in response.text
    assert albums.namespaces() == before


def test_removes_a_namespace_with_its_tags_after_asking(admin_browser: TestClient, albums: AlbumsService) -> None:
    post(admin_browser, f"{PATH}/new", name="series")
    albums.change("trip", add_tags=["series:first", "series:second"])
    albums.change("zoo", add_tags=["series:first"])

    question = admin_browser.get(f"{PATH}/series/delete").text
    response = post(admin_browser, f"{PATH}/series/delete")

    assert said(question, "alert") == "This will remove 2 tags from 2 albums. The albums stay."
    assert (response.status_code, response.headers["location"]) == (303, f"{PATH}?deleted=true")
    assert namespace(albums, "series") is None
    assert tags_of(albums, "trip") == ["category:comic", "general:summer", "general:sunny"]


def test_a_builtin_namespace_stays(admin_browser: TestClient, albums: AlbumsService) -> None:
    for response in (admin_browser.get(f"{PATH}/general/delete"), post(admin_browser, f"{PATH}/general/delete")):
        assert response.status_code == 409
        assert "Built-in namespaces cannot be deleted." in said(response.text, "alert")
    assert namespace(albums, "general") is not None


@pytest.mark.parametrize(
    ("query", "tags"),
    [
        ("", [("summer", 2), ("sunny", 1), ("autumn", 0)]),
        ("?sort=least_used", [("autumn", 0), ("sunny", 1), ("summer", 2)]),
        ("?sort=name", [("autumn", 0), ("summer", 2), ("sunny", 1)]),
        ("?search=Su", [("summer", 2), ("sunny", 1)]),
        ("?search=su&sort=least_used", [("sunny", 1), ("summer", 2)]),
        ("?search=mmer", []),
    ],
)
def test_lists_the_tags(
    admin_browser: TestClient, albums: AlbumsService, query: str, tags: list[tuple[str, int]]
) -> None:
    post(admin_browser, f"{PATH}/general/tags", tag_name="autumn")

    assert listed(admin_browser, query) == tags


def test_says_nothing_of_what_only_media_tags_have(admin_browser: TestClient, albums: AlbumsService) -> None:
    page = admin_browser.get(f"{PATH}/general/tags").text

    assert "<dt>Tags per album</dt>" in page
    for text in ("Folders", "placeholder=\"A tag", "A click opens"):
        assert text not in page


def test_adds_a_category_albums_may_have(admin_browser: TestClient, albums: AlbumsService) -> None:
    response = post(admin_browser, f"{PATH}/category/tags", tag_name="category:Sketch Book")

    assert (response.status_code, response.headers["location"]) == (303, f"{PATH}/category/tags?added=sketch_book")
    page = admin_browser.get(response.headers["location"]).text
    assert said(page, "status") == "The value category:sketch_book has been added."
    assert "fixed: albums may have only the values listed here" in page
    albums.change("empty", add_tags=["category:sketch_book"])
    assert tags_of(albums, "empty") == ["category:sketch_book"]


@pytest.mark.parametrize(
    ("typed", "status", "message"),
    [
        ("summer", 409, "The tag general:summer exists already."),
        ("a/b", 422, "cannot contain"),
        ("category:summer", 422, "Tags here are general tags."),
    ],
)
def test_a_tag_that_will_not_do_shows_why(
    admin_browser: TestClient, albums: AlbumsService, typed: str, status: int, message: str
) -> None:
    before = listed(admin_browser)

    response = post(admin_browser, f"{PATH}/general/tags", tag_name=typed)

    assert response.status_code == status
    assert message in said(response.text, "alert")
    assert f'value="{typed}"' in response.text
    assert listed(admin_browser) == before


def test_renames_a_tag_on_every_album(admin_browser: TestClient, albums: AlbumsService) -> None:
    response = post(
        admin_browser, f"{PATH}/general/tags/summer/rename", new_tag="Holi & Days", search="s", sort="name"
    )

    assert response.status_code == 303
    location = response.headers["location"]
    assert location == f"{PATH}/general/tags?search=s&sort=name&renamed=general%3Aholi_%26_days"
    assert said(admin_browser.get(location).text, "status").startswith("The albums now have general:holi_&_days")
    assert tags_of(albums, "zoo") == ["category:comic", "general:holi_&_days"]
    assert listed(admin_browser) == [("holi_&_days", 2), ("sunny", 1)]


def test_a_tag_with_special_characters_can_be_changed(admin_browser: TestClient, albums: AlbumsService) -> None:
    albums.change("empty", add_tags=["who?#1 & co"])
    page = admin_browser.get(f"{PATH}/general/tags?search=who").text
    [rename] = re.findall(r'action="([^"]+/rename)"', page)
    [delete] = re.findall(r'href="([^"]+/delete)"', page)

    assert "general:who?#1_&_co" in html.unescape(admin_browser.get(html.unescape(delete)).text)
    assert post(admin_browser, html.unescape(rename), new_tag="who").status_code == 303

    assert tags_of(albums, "empty") == ["general:who"]


def test_the_same_name_changes_nothing(admin_browser: TestClient, albums: AlbumsService) -> None:
    response = post(admin_browser, f"{PATH}/general/tags/summer/rename", new_tag="Summer")

    assert response.headers["location"] == f"{PATH}/general/tags?search=&sort=most_used"
    assert listed(admin_browser) == [("summer", 2), ("sunny", 1)]


def test_a_merge_asks_first(admin_browser: TestClient, albums: AlbumsService) -> None:
    albums.change("empty", add_tags=["sunny"])

    question = post(admin_browser, f"{PATH}/general/tags/sunny/rename", new_tag="summer")

    assert question.status_code == 200
    assert "Merge into <code>general:summer</code>?" in question.text
    assert "(2 albums). The 2 albums with\n<code>general:sunny</code> get it" in question.text
    assert listed(admin_browser) == [("summer", 2), ("sunny", 2)]

    response = post(admin_browser, f"{PATH}/general/tags/sunny/rename", new_tag="summer", confirmed="true")

    assert response.status_code == 303
    assert listed(admin_browser) == [("summer", 3)]
    assert tags_of(albums, "trip") == ["category:comic", "general:summer"]  # had both
    assert tags_of(albums, "empty") == ["general:summer"]


def test_a_refused_rename_stays_open_with_what_was_typed(admin_browser: TestClient, albums: AlbumsService) -> None:
    response = post(admin_browser, f"{PATH}/general/tags/summer/rename", new_tag="a/b")

    assert response.status_code == 422
    assert "cannot contain" in said(response.text, "alert")
    assert len(re.findall(r'<details class="rename" open>', response.text)) == 1
    assert 'value="a/b"' in response.text
    assert listed(admin_browser) == [("summer", 2), ("sunny", 1)]


def test_deletes_a_tag_after_asking(admin_browser: TestClient, albums: AlbumsService) -> None:
    question = admin_browser.get(f"{PATH}/category/tags/comic/delete").text
    assert "The value is taken off 2 albums and deleted" in question
    assert tags_of(albums, "zoo") == ["category:comic", "general:summer"]

    response = post(admin_browser, f"{PATH}/category/tags/comic/delete")

    assert (response.status_code, response.headers["location"]) == (303, f"{PATH}/category/tags?deleted=true")
    assert tags_of(albums, "zoo") == ["general:summer"]
    assert ("comic", 0) not in listed(admin_browser, name="category")


def test_shows_the_years_of_the_albums(admin_browser: TestClient, albums: AlbumsService) -> None:
    """Of the oldest photo of each, but not of a deleted one; empty has none."""
    user = log_in_app(admin_browser)
    photos = {"red": ("trip", 2019), "blue": ("trip", 2015), "green": ("zoo", 2015), "teal": ("zoo", 2001)}
    ids = {colour: upload_jpeg(admin_browser, user, colour, [f"album:{tag}"]) for colour, (tag, _) in photos.items()}
    with admin_browser.app.state.database.session() as session:
        for colour, (_tag, year) in photos.items():
            session.execute(update(MediaItem).where(MediaItem.id == ids[colour]).values(taken_at=datetime(year, 5, 1)))
        session.commit()

    assert listed(admin_browser, name="meta") == [("2001", 1), ("2015", 1)]

    delete(admin_browser, user, [ids["teal"]])

    assert listed(admin_browser, name="meta") == [("2015", 2)]
    assert listed(admin_browser, "?search=2016", name="meta") == []


def test_the_servers_tags_are_only_shown(admin_browser: TestClient, albums: AlbumsService) -> None:
    page = admin_browser.get(f"{PATH}/meta/tags").text
    assert "The server sets these tags" in page and 'name="tag_name"' not in page

    assert post(admin_browser, f"{PATH}/meta/tags", tag_name="2015").status_code == 422
    assert listed(admin_browser, name="meta") == []


@pytest.mark.parametrize(
    "path", ["nowhere/tags", "nowhere/delete", "nowhere/tags/summer/delete", "general/tags/nothing/delete"]
)
def test_what_does_not_exist_is_not_found(admin_browser: TestClient, path: str) -> None:
    assert admin_browser.get(f"{PATH}/{path}").status_code == 404
    if path.endswith("delete"):
        assert post(admin_browser, f"{PATH}/{path}").status_code == 404
