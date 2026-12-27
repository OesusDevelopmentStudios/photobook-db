# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import html
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from photobook_db.db.models import Namespace, Tag
from photobook_db.services.server_settings import SettingsChanges
from photobook_db.services.tags import NamespaceInfo, TagName, TagsService

from .conftest import post
from .test_menu import current_section


def namespace(tags: TagsService, name: str) -> NamespaceInfo | None:
    return next((namespace for namespace in tags.list_namespaces() if namespace.name == name), None)


def removable(page: str) -> list[str]:
    """The namespaces whose Remove button works."""
    return re.findall(r'href="/admin/namespaces/(\w+)/delete"', page)


def test_lists_the_namespaces_and_which_can_be_removed(admin_browser: TestClient, tags: TagsService) -> None:
    tags.create_namespace("weather", single_value=True)
    tags.create_namespace("species", single_value=False)
    admin_browser.app.state.server_settings.change(SettingsChanges(path_template="{species}/{year}"), None)

    page = admin_browser.get("/admin/namespaces").text

    for name in ("category", "author", "character", "album", "general", "weather", "species"):
        assert f"<code>{name}:</code>" in page
    assert removable(page) == ["weather"]
    assert 'title="Built-in namespaces cannot be removed."' in page
    assert 'title="The path template uses this namespace. Change the template first."' in page
    assert current_section(page) == "Media Tags"


@pytest.mark.parametrize("ticked, single_value", [({"single_value": "true"}, True), ({}, False)])
def test_creates_a_namespace(
    admin_browser: TestClient, tags: TagsService, ticked: dict[str, str], single_value: bool
) -> None:
    assert 'name="single_value"' in admin_browser.get("/admin/namespaces/new").text

    response = post(admin_browser, "/admin/namespaces/new", name=" Weather ", **ticked)

    assert (response.status_code, response.headers["location"]) == (303, "/admin/namespaces?created=true")
    created = namespace(tags, "weather")
    assert created is not None and created.single_value == single_value and not created.is_builtin


@pytest.mark.parametrize(
    "name, status, message",
    [
        ("author", 409, "Namespace exists."),
        ("year", 422, "Name: &#39;year&#39; is a search field"),
        ("two words", 422, "Name: 1 to 32 characters"),
    ],
    ids=["exists", "reserved", "invalid"],
)
def test_namespace_that_cannot_be_created_shows_why(
    admin_browser: TestClient, tags: TagsService, name: str, status: int, message: str
) -> None:
    before = tags.list_namespaces()

    response = post(admin_browser, "/admin/namespaces/new", name=name, single_value="true")

    assert response.status_code == status
    assert message in response.text
    assert f'value="{name}"' in response.text and " checked>" in response.text
    assert tags.list_namespaces() == before


def test_removes_an_unused_namespace(admin_browser: TestClient, tags: TagsService) -> None:
    tags.create_namespace("weather", single_value=True)

    response = post(admin_browser, "/admin/namespaces/weather/delete")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/namespaces?deleted=true")
    assert namespace(tags, "weather") is None


def test_asks_before_removing_a_namespace_and_its_tags(admin_browser: TestClient, tags: TagsService) -> None:
    tags.create_namespace("weather", single_value=True)
    with admin_browser.app.state.database.session() as session:
        weather = session.scalars(select(Namespace).where(Namespace.name == "weather")).one()
        session.add_all([Tag(namespace_id=weather.id, name="sunny"), Tag(namespace_id=weather.id, name="rainy")])
        session.commit()

    question = admin_browser.get("/admin/namespaces/weather/delete").text

    assert "This will remove 2 tags and affect\n0 photos and videos." in question

    response = post(admin_browser, "/admin/namespaces/weather/delete")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/namespaces?deleted=true")
    assert namespace(tags, "weather") is None
    assert not tags.tag_exists(TagName("weather", "sunny"))


def test_a_builtin_namespace_is_not_offered_for_removal(admin_browser: TestClient) -> None:
    response = admin_browser.get("/admin/namespaces/album/delete")

    assert response.status_code == 409
    assert "Built-in namespaces cannot be deleted." in response.text


def add_tags(admin_browser: TestClient, namespace_name: str, names: list[str]) -> None:
    """Tags no image has, straight into the database."""
    with admin_browser.app.state.database.session() as session:
        namespace_id = session.scalar(select(Namespace.id).where(Namespace.name == namespace_name))
        session.add_all(Tag(namespace_id=namespace_id, name=name) for name in names)
        session.commit()


def listed_tags(page: str) -> list[str]:
    return re.findall(r'<tr>\s*<td><a href="[^"]+"><code>([^<]+)</code></a></td>', page)


def test_the_list_is_the_medias(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/namespaces").text

    assert "<h1>Media Tags</h1>" in page
    assert "<code>author:sample_artist</code>" in page and "The albums' own tags." not in page
    assert re.findall(r"<th>([^<]*)</th>", page) == ["Namespace", "Tags per item", "Kind", "Folders", ""]


def test_each_namespace_has_an_edit_button(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/namespaces").text

    assert '<a class="icon-button" href="/admin/namespaces/author/tags" title="Edit"' in page
    assert "<td><code>author:</code></td>" in page  # the name itself is no link
    assert '<a class="icon-button" href="/admin/namespaces/meta/tags" title="View"' in page  # nothing to edit


def test_shows_the_namespace_and_its_tags(admin_browser: TestClient) -> None:
    add_tags(admin_browser, "author", ["sample_artist", "anon_one"])

    page = admin_browser.get("/admin/namespaces/author/tags").text

    assert "Namespace <code>author:</code>" in page
    assert "<dt>Tags per photo or video</dt>" in page
    assert "<dt>Folders</dt><dd>in the path template</dd>" in page
    assert 'placeholder="A tag nothing has yet' in page and "A click opens a tag's page" in html.unescape(page)
    assert listed_tags(page) == ["anon_one", "sample_artist"]  # the same count: by name


def test_finds_tags_starting_with_the_search(admin_browser: TestClient) -> None:
    add_tags(admin_browser, "general", ["harbour", "hills", "lake"])

    page = admin_browser.get("/admin/namespaces/general/tags", params={"search": "h"}).text

    assert listed_tags(page) == ["harbour", "hills"]


def test_pages_through_many_tags(admin_browser: TestClient) -> None:
    add_tags(admin_browser, "general", [f"tag_{number:03}" for number in range(101)])

    first = admin_browser.get("/admin/namespaces/general/tags").text
    next_path = re.search(r'href="([^"]+)">Next page</a>', first)

    assert len(listed_tags(first)) == 100 and "First page" not in first
    assert next_path is not None
    second = admin_browser.get(next_path.group(1).replace("&amp;", "&")).text
    assert listed_tags(second) == ["tag_100"]
    assert "Next page" not in second and "First page" in second
    assert 'name="cursor"' in second and 'name="cursor"' not in first  # a rename comes back to its page


def test_adds_a_tag_that_users_then_get_as_a_suggestion(admin_browser: TestClient) -> None:
    response = post(admin_browser, "/admin/namespaces/general/tags", tag_name=" Old Harbour ")

    assert (response.status_code, response.headers["location"]) == (
        303, "/admin/namespaces/general/tags?added=old_harbour"
    )
    page = admin_browser.get(response.headers["location"]).text
    assert "The tag <code>general:old_harbour</code> has been added." in page
    assert listed_tags(page) == ["old_harbour"]


@pytest.mark.parametrize(
    ("tag_name", "status", "message"),
    [("harbour", 409, "exists already"), ("a|b", 422, "Invalid tag")],
)
def test_says_why_a_tag_cannot_be_added(admin_browser: TestClient, tag_name: str, status: int, message: str) -> None:
    add_tags(admin_browser, "general", ["harbour"])

    response = post(admin_browser, "/admin/namespaces/general/tags", tag_name=tag_name)

    assert response.status_code == status
    assert message in response.text
    assert f'value="{tag_name}"' in response.text


def test_the_meta_namespace_takes_no_new_tags(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/namespaces/meta/tags").text

    assert "The server sets these tags from the files." in page
    assert 'name="tag_name"' not in page
    assert post(admin_browser, "/admin/namespaces/meta/tags", tag_name="video").status_code == 422


def test_sorts_by_the_columns_clicked(admin_browser: TestClient, tags: TagsService) -> None:
    for name in ("cat", "ant", "bee"):
        tags.create_tag(TagName("general", name))

    def links_and_directions(query: str) -> tuple[list[str], list[str]]:
        page = admin_browser.get(f"/admin/namespaces/general/tags{query}").text
        links = re.findall(r'<a class="sort" href="[^"]*sort=(\w+)">', page)
        directions = re.findall(r'aria-sort="(\w+)">', page)
        return links, directions

    assert links_and_directions("") == (["name", "least_used"], ["descending"])
    assert links_and_directions("?sort=least_used") == (["name", "most_used"], ["ascending"])
    assert links_and_directions("?sort=name") == (["name", "most_used"], ["ascending"])


def test_a_rename_keeps_the_sort(admin_browser: TestClient, tags: TagsService) -> None:
    tags.create_tag(TagName("general", "ant"))
    page = admin_browser.get("/admin/namespaces/general/tags?sort=name").text
    assert page.count('<input type="hidden" name="sort" value="name">') == 2  # the search's and the row's

    response = post(admin_browser, "/admin/namespaces/general/tags/ant/rename", new_tag="bee", sort="name")

    assert response.headers["location"] == "/admin/namespaces/general/tags?search=&sort=name&renamed=general%3Abee"


def test_suggests_a_namespaces_tags(admin_browser: TestClient, tags: TagsService) -> None:
    for tag in (TagName("general", "beach"), TagName("general", "boat"), TagName("author", "beatrix_sample")):
        tags.create_tag(tag)

    def suggested(path: str) -> list[str]:
        return admin_browser.get(f"/admin/namespaces/{path}").json()

    assert suggested("general/suggestions") == ["beach", "boat"]
    assert suggested("general/suggestions?typed=%20be") == ["beach"]
    assert suggested("author/suggestions?typed=be") == ["beatrix_sample"]


def test_suggests_nothing_without_a_login(client: TestClient) -> None:
    response = client.get("/admin/namespaces/general/suggestions", follow_redirects=False)

    assert response.status_code == 303 and response.headers["location"].startswith("/admin/")


@pytest.mark.parametrize("path", ["/admin/namespaces/nowhere/tags", "/admin/namespaces/general/tags?cursor=broken"])
def test_unknown_namespace_or_page_is_not_found(admin_browser: TestClient, path: str) -> None:
    assert admin_browser.get(path).status_code == 404


def test_the_category_page_lists_its_values(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/namespaces/category/tags").text

    assert "<dt>Values</dt><dd>fixed: photos and videos may have only the values listed here</dd>" in page
    assert "<h2>Add a value</h2>" in page and "<h2>Values</h2>" in page
    assert listed_tags(page) == ["artwork", "photo"]  # nothing has either: by name
    assert "Every photo and video with the value follows a change." in page


def test_messages_call_a_value_a_value(admin_browser: TestClient) -> None:
    path = "/admin/namespaces/category/tags"

    assert "instead of the old value." in admin_browser.get(f"{path}?renamed=category:scan").text
    assert "No values start with that." in admin_browser.get(f"{path}?search=zzz").text


def test_adds_a_category_value(admin_browser: TestClient, tags: TagsService) -> None:
    response = post(admin_browser, "/admin/namespaces/category/tags", tag_name="Scan")

    page = admin_browser.get(response.headers["location"]).text
    assert "The value <code>category:scan</code> has been added.\nPhotos and videos may have it now." in page
    assert tags.fixed_values()["category"] == ["photo", "artwork", "scan"]


def test_asks_before_deleting_a_value(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/namespaces/rating/tags/private/delete").text

    assert "Delete value <code>rating:private</code>?" in page
    assert "Nothing can be given it any more." in page
