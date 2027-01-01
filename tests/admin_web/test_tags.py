# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import html
import json
import re
from urllib.parse import unquote, urlencode

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.auth import Role
from photobook_db.services.tags import TagName, TagsService

from ..helpers import PASSWORD, jpeg_bytes, restrict
from .conftest import post


@pytest.fixture
def library(admin_browser: TestClient) -> None:
    """Three images: author:sample_artist on two of them, author:sam_other on one, summer on all."""
    token = admin_browser.app.state.auth.create_token("admin_user", PASSWORD, "test").token
    for colour, author in [("red", "sample_artist"), ("teal", "sample_artist"), ("navy", "sam_other")]:
        metadata = json.dumps({"original_filename": "beach.jpg", "authors": [author], "tags": ["summer", "q&a?#1"]})
        response = admin_browser.post(
            "/api/v1/media",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("beach.jpg", jpeg_bytes(colour, (8, 8)))},
            data={"metadata": metadata},
        )
        assert response.status_code == 201


def rows(page: str) -> dict[str, str]:
    """Each tag's row on a namespace page, by the tag's name."""
    found = re.findall(r'<tr>\s*<td><a href="[^"]+"><code>([^<]+)</code></a></td>(.*?)</tr>', page, re.DOTALL)
    return dict(found)


def test_each_tag_shows_how_many_have_it(admin_browser: TestClient, library: None) -> None:
    page = admin_browser.get("/admin/namespaces/author/tags").text

    assert ">Photos and videos</a>" in page
    assert "<td>2</td>" in rows(page)["sample_artist"]
    assert "<td>1</td>" in rows(page)["sam_other"]


def test_each_tag_links_to_its_page_and_has_a_rename_field(admin_browser: TestClient, library: None) -> None:
    page = admin_browser.get("/admin/namespaces/author/tags").text
    row = rows(page)["sam_other"]

    assert '<td><a href="/admin/namespaces/author/tags/sam_other"><code>sam_other</code></a></td>' in page
    assert '<form method="post" action="/admin/namespaces/author/tags/sam_other/rename"' in row
    assert 'value="sam_other"' in row  # the name only: the page shows the namespace
    assert '<details class="rename">' in row  # closed until the pencil is clicked
    assert "/delete" not in row  # on the tag's page


def test_tags_with_special_characters_get_working_addresses(admin_browser: TestClient, library: None) -> None:
    page = admin_browser.get("/admin/namespaces/general/tags").text

    assert '<a href="/admin/namespaces/general/tags/q%26a%3F%231"><code>q&amp;a?#1</code></a>' in page
    tag_page = admin_browser.get("/admin/namespaces/general/tags/q%26a%3F%231").text
    assert "Tag <code>general:q&amp;a?#1</code>" in tag_page
    question = admin_browser.get("/admin/namespaces/general/tags/q%26a%3F%231/delete").text
    assert "taken off 3 photos and videos" in question


def test_tags_the_server_sets_have_no_buttons(admin_browser: TestClient, library: None) -> None:
    page = admin_browser.get("/admin/namespaces/meta/tags").text

    assert "jpeg" in rows(page)
    assert "/rename" not in page and "/delete" not in page

    response = post(admin_browser, "/admin/namespaces/meta/tags/jpeg/delete")  # sent all the same

    assert response.status_code == 422
    assert "The server sets the meta tags from the files" in response.text


def test_renames_a_tag(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    response = post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="Summer Holiday")

    location = response.headers["location"]
    assert location == "/admin/namespaces/general/tags?search=&renamed=general%3Asummer_holiday"
    assert tags.media_count(TagName("general", "summer")) is None
    assert tags.media_count(TagName("general", "summer_holiday")) == 3
    page = admin_browser.get(location).text
    assert "The photos and videos now have <code>general:summer_holiday</code> instead of the old tag." in page
    assert list(rows(page)) == ["q&amp;a?#1", "summer_holiday"]  # the other tags stay in sight


def test_a_rename_comes_back_to_the_page_the_row_was_on(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    for number in range(101):
        tags.create_tag(TagName("general", f"tag_{number:03}"))
    first = admin_browser.get("/admin/namespaces/general/tags", params={"search": "tag_"}).text
    next_link = re.search(r'cursor=([^"]+)">Next page</a>', first)
    assert next_link is not None
    cursor = unquote(html.unescape(next_link.group(1)))  # as the rename form sends it

    response = post(
        admin_browser, "/admin/namespaces/general/tags/tag_100/rename", new_tag="tag_200", search="tag_", cursor=cursor
    )

    location = response.headers["location"]
    assert location.startswith(f"/admin/namespaces/general/tags?{urlencode({'search': 'tag_', 'cursor': cursor})}&")
    assert list(rows(admin_browser.get(location).text)) == ["tag_200"]


def test_a_new_name_stays_in_the_namespace(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    response = post(admin_browser, "/admin/namespaces/author/tags/sam_other/rename", new_tag="anon_two")

    location = response.headers["location"]
    assert location.startswith("/admin/namespaces/author/tags?search=&renamed=author%3Aanon_two&relayout_job=")
    assert tags.media_count(TagName("author", "anon_two")) == 1


def test_a_colon_that_names_no_namespace_is_part_of_the_name(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="re:zero")

    assert tags.media_count(TagName("general", "re:zero")) == 3


def test_a_rename_into_another_namespace_is_refused(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    response = post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="album:summer")

    assert response.status_code == 422
    assert "Invalid tag. A tag stays in its namespace" in response.text
    assert 'value="album:summer"' in rows(response.text)["summer"]
    assert tags.media_count(TagName("general", "summer")) == 3
    assert not tags.tag_exists(TagName("album", "summer"))


def test_a_rename_may_name_its_own_namespace(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="general:holiday")

    assert tags.media_count(TagName("general", "holiday")) == 3


def test_merging_into_a_path_tag_links_to_the_job_that_moves_the_files(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    path = "/admin/namespaces/author/tags/sam_other/rename"
    response = post(admin_browser, path, new_tag="author:sample_artist", confirmed="true")

    location = response.headers["location"]
    job_id = int(location.rsplit("relayout_job=", 1)[1])
    assert tags.media_count(TagName("author", "sample_artist")) == 3
    assert f'<a href="/admin/jobs/{job_id}">Job {job_id}</a> moves' in admin_browser.get(location).text


def test_a_merge_asks_first(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    response = post(
        admin_browser, "/admin/namespaces/author/tags/sam_other/rename", new_tag="sample_artist", search="sam"
    )

    assert response.status_code == 200
    page = response.text
    assert (
        "You are about to merge <code>author:sam_other</code> into the existing tag <code>author:sample_artist</code>. "
        "Its\n1 photo or video gets <code>author:sample_artist</code> instead (2 photos and videos have it now), and"
    ) in page
    assert '<form method="post" action="/admin/namespaces/author/tags/sam_other/rename">' in page
    assert 'name="new_tag" value="sample_artist"' in page and 'name="confirmed" value="true"' in page
    assert '<a class="button secondary" href="/admin/namespaces/author/tags?search=sam">Cancel</a>' in page
    assert "<h2>Implications</h2>" not in page  # none dropped
    assert tags.media_count(TagName("author", "sam_other")) == 1  # nothing merged yet


def test_a_merge_lists_the_implications_it_drops(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    tags.create_namespace("form", single_value=True)
    tag_admin = admin_browser.app.state.tag_admin
    tag_admin.add_implication(TagName("general", "q&a?#1"), "form:artwork", None)
    tag_admin.add_implication(TagName("general", "summer"), "form:artwork", None)
    tag_admin.add_implication(TagName("general", "summer"), "warm", None)
    tag_admin.create_tag("general:holiday")
    tag_admin.add_implication(TagName("general", "holiday"), "form:photo", None)
    before = tags.implications()

    page = post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="holiday").text

    assert "<code>general:holiday</code> keeps its own and will imply:</p>\n<ul><li><code>form:photo</code>" in page
    dropped = ("form:artwork", "general:warm")
    assert "Dropped, as they clash with those, would repeat one or go round in a circle:</p>\n<ul>" + "".join(
        f"<li><code>general:summer</code> → <code>{implied}</code></li>" for implied in dropped
    ) in page
    assert "Dropped from other tags, as they would give the same photos and videos another value:</p>\n<ul>" + (
        "<li><code>general:q&amp;a?#1</code> → <code>form:artwork</code></li>"
    ) in page
    assert tags.implications() == before


def test_an_owner_merge_lists_the_tags_that_merge_with_it(admin_browser: TestClient, tags: TagsService) -> None:
    for owner in ("studio_a", "studio_b"):
        tags.create_tag(TagName("character", "hero", owner))
    tags.create_tag(TagName("character", "villain", "studio_a"))

    page = post(admin_browser, "/admin/namespaces/copyright/tags/studio_a/rename", new_tag="studio_b").text

    assert "merge <code>copyright:studio_a</code> into the existing tag <code>copyright:studio_b</code>" in page
    assert "<li><code>character:hero@studio_a</code> into <code>character:hero@studio_b</code></li>" in page
    assert "villain" not in page  # renamed, not merged


def test_restricted_tags_follow_a_rename(admin_browser: TestClient, library: None) -> None:
    restricted_user = admin_browser.app.state.auth.create_user("restricted_user", PASSWORD, Role.USER)
    restrict(admin_browser.app.state, restricted_user.id, ["general:summer"])

    post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="holiday")

    assert list(admin_browser.app.state.access.limits(restricted_user.id).restricted_tags) == ["general:holiday"]


def test_a_refused_rename_keeps_its_row_open_with_what_was_typed(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    response = post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="a|b", search="sum")

    assert response.status_code == 422
    assert "Invalid tag. A tag name cannot contain &#39;|&#39;" in response.text
    row = rows(response.text)["summer"]
    assert '<details class="rename" open>' in row and 'value="a|b"' in row
    assert 'name="search" value="sum"' in row  # the same page as before
    assert tags.media_count(TagName("general", "summer")) == 3


def test_deletes_a_tag_after_asking(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    question = admin_browser.get("/admin/namespaces/general/tags/summer/delete").text
    assert "The tag is taken off 3 photos and videos" in question
    assert '<a class="button secondary" href="/admin/namespaces/general/tags/summer">Cancel</a>' in question

    response = post(admin_browser, "/admin/namespaces/general/tags/summer/delete")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/namespaces/general/tags?deleted=true")
    assert tags.media_count(TagName("general", "summer")) is None
    assert "The tag has been deleted." in admin_browser.get(response.headers["location"]).text


def test_deleting_a_path_tag_links_to_the_job(admin_browser: TestClient, library: None) -> None:
    location = post(admin_browser, "/admin/namespaces/author/tags/sam_other/delete").headers["location"]

    assert location.startswith("/admin/namespaces/author/tags?deleted=true&relayout_job=")
    assert "moves the affected files" in admin_browser.get(location).text


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_deleting_an_unknown_tag_is_a_404_page(admin_browser: TestClient, method: str) -> None:
    path = "/admin/namespaces/author/tags/nobody/delete"
    response = admin_browser.get(path) if method == "GET" else post(admin_browser, path)

    assert response.status_code == 404
    assert "This tag does not exist" in response.text


def test_a_tag_has_a_page(admin_browser: TestClient, library: None) -> None:
    page = admin_browser.get("/admin/namespaces/author/tags/sample_artist").text

    assert "<h1>Tag <code>author:sample_artist</code></h1>" in page
    assert 'href="/admin/namespaces/author/tags" aria-label="Back to the namespace"' in page
    assert '<dt>Namespace</dt><dd><a href="/admin/namespaces/author/tags"><code>author:</code></a></dd>' in page
    assert "<dt>Photos and videos</dt><dd>2</dd>" in page
    assert '<form method="post" action="/admin/namespaces/author/tags/sample_artist/rename"' in page
    assert 'name="from_tag_page" value="true"' in page and 'value="sample_artist"' in page
    assert '<a class="button danger" href="/admin/namespaces/author/tags/sample_artist/delete">' in page


def test_an_owned_tag_has_a_page_at_its_name_with_the_owner(admin_browser: TestClient, tags: TagsService) -> None:
    tags.create_tag(TagName("character", "hero", "studio_a"))

    listed = admin_browser.get("/admin/namespaces/character/tags").text
    page = admin_browser.get("/admin/namespaces/character/tags/hero%40studio_a").text

    assert '<a href="/admin/namespaces/character/tags/hero%40studio_a"><code>hero@studio_a</code></a>' in listed
    assert "<h1>Tag <code>character:hero@studio_a</code></h1>" in page
    assert 'value="hero@studio_a"' in page


def test_fixed_values_and_the_servers_tags_have_pages_too(admin_browser: TestClient, library: None) -> None:
    value = admin_browser.get("/admin/namespaces/rating/tags/public").text
    server_tag = admin_browser.get("/admin/namespaces/meta/tags/jpeg").text

    assert "<h1>Value <code>rating:public</code></h1>" in value and "/rename" in value
    assert "<h1>Tag <code>meta:jpeg</code></h1>" in server_tag
    assert "/rename" not in server_tag and "/delete" not in server_tag
    assert "The server sets the meta tags from the files." in server_tag


def test_an_unknown_tag_has_no_page(admin_browser: TestClient) -> None:
    response = admin_browser.get("/admin/namespaces/general/tags/nobody")

    assert response.status_code == 404
    assert "This tag does not exist" in response.text


def test_a_rename_on_the_tag_page_opens_the_renamed_tag(admin_browser: TestClient, library: None) -> None:
    path = "/admin/namespaces/author/tags/sam_other/rename"
    response = post(admin_browser, path, new_tag="anon_two", from_tag_page="true")

    location = response.headers["location"]
    assert location.startswith("/admin/namespaces/author/tags/anon_two?renamed_from=author%3Asam_other&relayout_job=")
    page = admin_browser.get(location).text
    assert "The photos and videos now have this tag instead of <code>author:sam_other</code>." in page
    assert "moves the affected files to their new folders" in page


def test_a_refused_rename_on_the_tag_page_stays_there(admin_browser: TestClient, library: None) -> None:
    response = post(admin_browser, "/admin/namespaces/general/tags/summer/rename", new_tag="a|b", from_tag_page="true")

    assert response.status_code == 422
    assert "<h1>Tag <code>general:summer</code></h1>" in response.text
    assert "Invalid tag. A tag name cannot contain &#39;|&#39;" in response.text
    assert 'value="a|b"' in response.text


def test_a_merge_from_the_tag_page_comes_back_to_a_tag_page(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    path = "/admin/namespaces/author/tags/sam_other/rename"

    question = post(admin_browser, path, new_tag="sample_artist", from_tag_page="true").text

    assert '<a class="button secondary" href="/admin/namespaces/author/tags/sam_other">Cancel</a>' in question
    assert '<input type="hidden" name="from_tag_page" value="true">' in question
    response = post(admin_browser, path, new_tag="sample_artist", from_tag_page="true", confirmed="true")
    assert response.headers["location"].startswith("/admin/namespaces/author/tags/sample_artist?renamed_from=")
    assert tags.media_count(TagName("author", "sample_artist")) == 3


def test_a_tag_page_has_an_owner_section(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    tags.create_tag(TagName("copyright", "studio_a"))

    page = admin_browser.get("/admin/namespaces/general/tags/summer").text

    assert "<p>No owner.</p>" in page
    assert '<form method="post" action="/admin/namespaces/general/tags/summer/owner"' in page
    assert '<datalist id="owners"><option value="studio_a"></datalist>' in page
    assert 'aria-label="Set Owner"' in page and "Remove Owner" not in page


@pytest.mark.parametrize("path", ["rating/tags/public", "meta/tags/jpeg", "author/tags/sam_other"])
def test_some_tags_have_no_owner_section(
    admin_browser: TestClient, tags: TagsService, library: None, path: str
) -> None:
    tags.create_tag(TagName("copyright", "studio_a"))

    assert "<h2>Owner</h2>" not in admin_browser.get(f"/admin/namespaces/{path}").text


def test_setting_an_owner_asks_then_changes_every_item(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    path = "/admin/namespaces/general/tags/summer/owner"

    question = post(admin_browser, path, owner="Studio A").text

    assert "<h1>Set the owner of <code>general:summer</code>?</h1>" in question
    assert (
        "Its 3 photos and videos get <code>general:summer@studio_a</code> instead of\n<code>general:summer</code>, and"
    ) in question
    assert "Their copyright tags follow the owner: <code>copyright:studio_a</code>, a new owner." in question
    assert 'name="owner" value="Studio A"' in question and 'name="confirmed" value="true"' in question
    assert '<a class="button secondary" href="/admin/namespaces/general/tags/summer">Cancel</a>' in question
    assert tags.media_count(TagName("general", "summer")) == 3  # nothing changed yet

    response = post(admin_browser, path, owner="Studio A", confirmed="true")

    location = response.headers["location"]
    assert location == "/admin/namespaces/general/tags/summer%40studio_a?renamed_from=general%3Asummer"
    assert tags.media_count(TagName("general", "summer", "studio_a")) == 3
    page = admin_browser.get(location).text
    assert 'Owned by <a href="/admin/namespaces/copyright/tags/studio_a"><code>copyright:studio_a</code></a>' in page
    assert 'aria-label="Change Owner"' in page and 'aria-label="Remove Owner"' in page


# A copyright tag is one tag of its name: it gets the owner itself, and its page keeps its address.
def test_a_copyright_tag_gets_an_owner_after_asking(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    admin_browser.app.state.tag_admin.set_owner(TagName("general", "summer"), "game_a", None)
    path = "/admin/namespaces/copyright/tags/game_a"
    assert "<p>No owner.</p>" in admin_browser.get(path).text

    question = post(admin_browser, f"{path}/owner", owner="Studio A").text

    assert "<h1>Set the owner of <code>copyright:game_a</code>?</h1>" in question
    assert "<code>copyright:game_a</code> then belongs to\n<code>copyright:studio_a</code>, a new owner." in question
    assert "and those of the tags it owns,\nget <code>copyright:studio_a</code>." in question
    response = post(admin_browser, f"{path}/owner", owner="Studio A", confirmed="true")
    assert response.headers["location"] == f"{path}?renamed_from=copyright%3Agame_a"
    page = admin_browser.get(path).text
    assert 'Owned by <a href="/admin/namespaces/copyright/tags/studio_a"><code>copyright:studio_a</code></a>' in page
    assert tags.copyright_owners() == {"game_a": "studio_a"}
    assert tags.media_count(TagName("copyright", "studio_a")) == 3  # the items of summer@game_a


def test_a_copyright_owner_beyond_two_levels_is_refused(
    admin_browser: TestClient, tags: TagsService, library: None
) -> None:
    tags.create_tag(tags.resolve_tags(["copyright:game_a@studio_a"])[0])

    page = post(admin_browser, "/admin/namespaces/copyright/tags/studio_a/owner", owner="holding").text

    assert "copyright:studio_a owns copyright:game_a: a copyright tag that owns another has no owner." in page
    assert tags.copyright_owners() == {"game_a": "studio_a"}


def test_a_studio_with_games_has_no_owner_section(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    tags.create_tag(tags.resolve_tags(["copyright:game_a@studio_a"])[0])

    page = admin_browser.get("/admin/namespaces/copyright/tags/studio_a").text

    assert "<h2>Owner</h2>" not in page


# Not itself, nor one that has an owner; an ordinary tag may belong to any.
def test_offers_only_owners_a_tag_may_have(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    tags.create_tag(tags.resolve_tags(["copyright:game_a@studio_a"])[0])
    tags.create_tag(TagName("copyright", "game_b"))

    copyright_page = admin_browser.get("/admin/namespaces/copyright/tags/game_b").text
    general_page = admin_browser.get("/admin/namespaces/general/tags/summer").text

    assert '<datalist id="owners"><option value="studio_a"></datalist>' in copyright_page
    assert "It stays this tag. Its photos and videos, and those of the tags it owns" in copyright_page
    options = '<option value="game_a"><option value="game_b"><option value="studio_a">'
    assert f'<datalist id="owners">{options}</datalist>' in general_page


def test_an_owner_change_that_merges_says_so(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    tags.create_namespace("form", single_value=True)
    tag_admin = admin_browser.app.state.tag_admin
    tag_admin.create_tag("general:summer@studio_a")
    tag_admin.add_implication(TagName("general", "summer"), "form:artwork", None)
    tag_admin.add_implication(TagName("general", "summer", "studio_a"), "form:photo", None)

    question = post(admin_browser, "/admin/namespaces/general/tags/summer/owner", owner="studio_a").text

    assert "exists already (0 photos and videos\nhave it), so the two merge, and" in question
    assert "Their copyright tags follow the owner: <code>copyright:studio_a</code>." in question  # not new
    assert "<li><code>general:summer</code> → <code>form:artwork</code></li>" in question


def test_removing_the_owner_asks_then_takes_it_off(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    admin_browser.app.state.tag_admin.set_owner(TagName("general", "summer"), "studio_a", None)
    path = "/admin/namespaces/general/tags/summer%40studio_a/owner"

    question = post(admin_browser, path, owner="").text

    assert "<h1>Remove the owner of <code>general:summer@studio_a</code>?</h1>" in question
    assert "copyright tags follow" not in question and "Remove Owner</button>" in question
    response = post(admin_browser, path, owner="", confirmed="true")
    assert response.headers["location"].startswith("/admin/namespaces/general/tags/summer?renamed_from=")
    assert tags.media_count(TagName("general", "summer")) == 3
    assert not tags.tag_exists(TagName("general", "summer", "studio_a"))


def test_a_refused_owner_shows_on_the_tag_page(admin_browser: TestClient, library: None) -> None:
    response = post(admin_browser, "/admin/namespaces/general/tags/summer/owner", owner="a@b")

    assert response.status_code == 422
    assert "<h1>Tag <code>general:summer</code></h1>" in response.text
    assert "An owner&#39;s name cannot contain &#39;@&#39;" in response.text
    assert 'placeholder="An owner, such as a studio or an artist" value="a@b"' in response.text


def test_the_same_owner_again_changes_nothing(admin_browser: TestClient, library: None) -> None:
    admin_browser.app.state.tag_admin.set_owner(TagName("general", "summer"), "studio_a", None)

    response = post(admin_browser, "/admin/namespaces/general/tags/summer%40studio_a/owner", owner="Studio A")

    assert response.status_code == 303
    assert response.headers["location"] == "/admin/namespaces/general/tags/summer%40studio_a"


def test_an_owners_page_lists_the_tags_it_owns(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    admin_browser.app.state.tag_admin.set_owner(TagName("general", "summer"), "studio_a", None)
    tags.create_tag(TagName("character", "hero", "studio_a"))
    tags.create_tag(TagName("copyright", "studio_b"))

    page = admin_browser.get("/admin/namespaces/copyright/tags/studio_a").text
    owned = re.findall(r'<tr><td><a href="([^"]+)"><code>([^<]+)</code></a></td><td>(\d+)</td></tr>', page)

    assert "<h2>Owned tags</h2>" in page
    assert owned == [
        ("/admin/namespaces/character/tags/hero%40studio_a", "character:hero@studio_a", "0"),
        ("/admin/namespaces/general/tags/summer%40studio_a", "general:summer@studio_a", "3"),
    ]
    assert "It owns no tags." in admin_browser.get("/admin/namespaces/copyright/tags/studio_b").text


def test_the_admin_adds_renames_and_deletes_owners_like_other_tags(
    admin_browser: TestClient, tags: TagsService
) -> None:
    tags.create_tag(TagName("general", "hero", "studio_a"))

    listed = admin_browser.get("/admin/namespaces/copyright/tags").text
    page = admin_browser.get("/admin/namespaces/copyright/tags/studio_a").text

    assert '<form method="post" action="/admin/namespaces/copyright/tags"' in listed  # adds an owner
    assert '<form method="post" action="/admin/namespaces/copyright/tags/studio_a/rename"' in listed
    assert "The server sets" not in listed and "The server sets" not in page
    assert "<h2>Rename</h2>" in page and 'href="/admin/namespaces/copyright/tags/studio_a/delete"' in page
    path = "/admin/namespaces/copyright/tags/studio_a/rename"
    response = post(admin_browser, path, new_tag="studio_b", from_tag_page="true")
    assert response.headers["location"] == "/admin/namespaces/copyright/tags/studio_b?renamed_from=copyright%3Astudio_a"
    assert tags.tag_exists(TagName("general", "hero", "studio_b"))


def test_deleting_an_owner_says_its_tags_stay(admin_browser: TestClient, tags: TagsService) -> None:
    tags.create_tag(TagName("general", "hero", "studio_a"))

    page = admin_browser.get("/admin/namespaces/copyright/tags/studio_a").text
    question = admin_browser.get("/admin/namespaces/copyright/tags/studio_a/delete").text

    assert "The tags it owns stay, without an owner" in page
    assert "<code>hero@studio_a</code> becomes <code>hero</code>, merged\ninto <code>hero</code>" in question
    assert "The tags it owns stay" not in admin_browser.get("/admin/namespaces/general/tags/hero%40studio_a").text


def general_link(name: str) -> str:
    return f'<a href="/admin/namespaces/general/tags/{name}"><code>general:{name}</code></a>'


def test_a_tag_page_shows_what_it_implies_and_what_implies_it(admin_browser: TestClient) -> None:
    tag_admin = admin_browser.app.state.tag_admin
    for tag in ("house", "cottage"):
        tag_admin.create_tag(f"general:{tag}")
    tag_admin.add_implication(TagName("general", "house"), "building", None)
    tag_admin.add_implication(TagName("general", "building"), "structure", None)
    tag_admin.add_implication(TagName("general", "cottage"), "house", None)

    page = admin_browser.get("/admin/namespaces/general/tags/house").text

    assert '<td><a href="/admin/namespaces/general/tags/building"><code>general:building</code></a></td>' in page
    assert '<form method="post" action="/admin/namespaces/general/tags/house/implications/remove">' in page
    assert '<input type="hidden" name="implied" value="general:building">' in page
    assert f"Which imply in turn:\n{general_link('structure')}." in page
    assert f"<h2>Implied by</h2>\n\n<p>{general_link('cottage')}</p>" in page
    assert "<p>Nothing.</p>" in admin_browser.get("/admin/namespaces/general/tags/structure").text


@pytest.mark.parametrize("path", ["album/tags/trip", "copyright/tags/studio_a", "meta/tags/jpeg"])
def test_some_tags_have_no_implications(admin_browser: TestClient, tags: TagsService, library: None, path: str) -> None:
    tags.create_tag(TagName("album", "trip"))
    tags.create_tag(TagName("copyright", "studio_a"))

    page = admin_browser.get(f"/admin/namespaces/{path}").text

    assert "<h2>Implies</h2>" not in page and "<h2>Implied by</h2>" not in page


def test_adds_an_implication_on_the_tag_page(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    path = "/admin/namespaces/general/tags/summer/implications"
    response = post(admin_browser, path, implied_namespace="general", implied="Warm")

    assert response.headers["location"] == "/admin/namespaces/general/tags/summer?implied=general%3Awarm"
    assert "It implies <code>general:warm</code> now: its photos and videos have that too." in (
        admin_browser.get(response.headers["location"]).text
    )
    assert tags.media_count(TagName("general", "warm")) == 3


def test_an_implied_folder_tag_links_to_the_job_that_moves_the_files(admin_browser: TestClient, library: None) -> None:
    admin_browser.app.state.tags.create_namespace("place", single_value=True)
    admin_browser.app.state.storage.set_path_template("{place}/{year}")
    path = "/admin/namespaces/general/tags/summer/implications"
    response = post(admin_browser, path, implied_namespace="place", implied="coast")

    location = response.headers["location"]
    assert location.startswith("/admin/namespaces/general/tags/summer?implied=place%3Acoast&relayout_job=")
    assert "moves the affected files to their new folders" in admin_browser.get(location).text


def test_a_refused_implication_shows_on_the_tag_page(admin_browser: TestClient, library: None) -> None:
    path = "/admin/namespaces/general/tags/summer/implications"
    response = post(admin_browser, path, implied_namespace="general", implied="summer")

    assert response.status_code == 422
    assert "Invalid implication. general:summer would imply general:summer again" in response.text
    assert 'aria-label="Implied tag" placeholder="Tag" value="summer"' in response.text


def test_picks_the_implied_tags_namespace(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    page = admin_browser.get("/admin/namespaces/general/tags/summer").text

    options = re.findall(r'<option value="(\w+)"( selected)?>\w+:</option>', page)
    assert [name for name, selected in options if selected] == ["general"]
    imply_nothing = {"author", "category", "album", "meta", "copyright"}
    assert {name for name, _selected in options}.isdisjoint(imply_nothing)
    assert '<option value="summer">' in page  # suggested without the script too

    path = "/admin/namespaces/general/tags/summer/implications"
    refused = post(admin_browser, path, implied_namespace="rating", implied="painting").text

    assert "rating is one of: " in refused
    assert '<option value="rating" selected>' in refused and '<option value="private">' in refused


def test_a_namespace_typed_before_the_implied_tag_counts(admin_browser: TestClient, library: None) -> None:
    path = "/admin/namespaces/general/tags/summer/implications"

    response = post(admin_browser, path, implied_namespace="general", implied="character:hero")

    assert "implied=character%3Ahero" in response.headers["location"]


def test_removes_an_implication_on_the_tag_page(admin_browser: TestClient, tags: TagsService, library: None) -> None:
    admin_browser.app.state.tag_admin.add_implication(TagName("general", "summer"), "warm", None)
    path = "/admin/namespaces/general/tags/summer/implications/remove"

    response = post(admin_browser, path, implied="general:warm")

    assert response.headers["location"] == "/admin/namespaces/general/tags/summer?unimplied=general%3Awarm"
    page = admin_browser.get(response.headers["location"]).text
    assert "It no longer implies <code>general:warm</code>; its photos and videos keep the tags they have." in page
    assert tags.implications() == {} and tags.media_count(TagName("general", "warm")) == 3
    again = post(admin_browser, path, implied="general:warm")
    assert again.status_code == 404 and "Implication not found" in again.text


def test_deleting_a_rating_says_what_its_items_get(admin_browser: TestClient, tags: TagsService) -> None:
    page = admin_browser.get("/admin/namespaces/rating/tags/public/delete").text

    assert "They get <code>rating:private</code> instead: every photo and video has a rating." in page

    assert post(admin_browser, "/admin/namespaces/rating/tags/public/delete").status_code == 303
    assert [tag.name for tag in tags.ratings()] == ["private"]
    last = admin_browser.get("/admin/namespaces/rating/tags/private/delete")
    assert last.status_code == 409 and "Every photo and video needs a rating." in last.text
