# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The Duplicates page: what the tagger found to be nearly the same, in a table and side by side."""

import re
from collections.abc import Iterable

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import update

from photobook_db.admin_web import duplicates
from photobook_db.db.models import MediaItem
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import Role
from photobook_db.services.auto_tagging import Fingerprints
from photobook_db.services.auto_tagging._fingerprints import DuplicatePair

from ..helpers import PASSWORD, change_tags, jpeg_bytes, make_video, media_id_of, upload_jpeg
from .conftest import Edition, post
from .test_menu import current_section, sections_in

COLOURS = ("red", "green", "blue", "teal", "navy", "olive", "maroon", "purple")


@pytest.fixture
def app_user(edition: Edition) -> dict[str, str]:
    edition.browser.app.state.auth.create_user("app_user", PASSWORD, Role.USER, may_delete_media=True)
    login = {"username": "app_user", "password": PASSWORD, "device_name": "t"}
    token = edition.browser.post("/api/v1/auth/tokens", json=login).json()["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def media_ids(edition: Edition, app_user: dict[str, str]) -> list[int]:
    """The larger an id, the smaller its picture: a set lists them in this order."""
    return [upload_jpeg(edition.browser, app_user, colour) for colour in COLOURS]


def find(client: TestClient, *pairs: tuple[int, int, float]) -> None:
    """As the tagger saves them"""
    state = client.app.state
    fingerprints: Fingerprints = state.duplicates._fingerprints
    fingerprints.prepare()
    sha256 = {media.id: media.sha256 for pair in pairs for media in state.media.get_media_list(list(pair[:2]))}
    fingerprints.save_duplicates(
        DuplicatePair(*sorted((sha256[first], sha256[second])), likeness) for first, second, likeness in pairs
    )
    with state.database.session() as session:
        for media_id in sha256:
            session.execute(update(MediaItem).where(MediaItem.id == media_id).values(width=1000 - media_id, height=500))
        session.commit()


def rows(page: str) -> list[str]:
    return re.findall(r'<tr>\s*<td class="thumbnails">.*?</tr>', page, re.DOTALL)


def links(html: str) -> list[int]:
    return [int(found) for found in re.findall(r'<a href="/admin/duplicates/(\d+)"', html)]


def thumbnails(html: str) -> list[int]:
    return [int(found) for found in re.findall(r'<img src="/admin/duplicates/media/(\d+)/thumbnail"', html)]


def numbers(row: str) -> list[str]:
    return re.findall(r'<td class="number">([^<]+)</td>', row)


def neighbours(page: str) -> list[tuple[str, str]]:
    return re.findall(r'href="/admin/duplicates([^"]*)" rel="(\w+)"', page)


def greyed_out(page: str) -> list[str]:
    """What the buttons without anywhere to go say"""
    buttons = re.findall(r'<button type="button"([^>]*) disabled>(.*?)</button>', page, re.DOTALL)
    return [title[1] if (title := re.search(r'title="([^"]+)"', given)) else text for given, text in buttons]


def found(page: str) -> str:
    """The number in the box above the table"""
    [number] = re.findall(r'<span class="tile-name">Found</span>\s*<strong>([^<]+)</strong>', page)
    return number


def test_only_the_auto_tagging_edition_has_the_page(admin_browser: TestClient) -> None:
    assert "Duplicates" not in sections_in(admin_browser.get("/admin").text)
    assert admin_browser.get("/admin/duplicates").status_code == 404
    assert admin_browser.get("/admin/duplicates/1").status_code == 404


def test_says_when_there_are_none(edition: Edition) -> None:
    page = edition.browser.get("/admin/duplicates").text

    assert current_section(page) == "Duplicates"
    assert "No duplicates found." in page and "<table" not in page


def test_a_row_is_a_set_and_opens_it(edition: Edition, media_ids: list[int]) -> None:
    a, b, c, d, e = media_ids[:5]
    find(edition.browser, (a, b, 0.9849), (c, d, 1.0), (d, e, 0.98))

    page = edition.browser.get("/admin/duplicates").text

    first, second = rows(page)
    assert (links(first), thumbnails(first), numbers(first)) == ([c], [c, d, e], ["3", "100%"])
    assert (links(second), thumbnails(second), numbers(second)) == ([a], [a, b], ["2", "98.4%"])
    assert found(page) == "2" and 'class="page-steps"' not in page


def test_a_row_shows_a_few_thumbnails(edition: Edition, media_ids: list[int]) -> None:
    find(edition.browser, *((media_ids[0], other, 0.99) for other in media_ids[1:]))

    page = edition.browser.get("/admin/duplicates").text

    [row] = rows(page)
    assert thumbnails(row) == media_ids[:6]
    assert "+2 more" in row and numbers(row)[0] == "8"
    assert found(page) == "1"


def test_a_long_list_has_pages(edition: Edition, media_ids: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(duplicates, "PAGE_SIZE", 2)
    find(edition.browser, *((first, second, 0.99) for first, second in zip(media_ids[::2], media_ids[1::2])))
    address = "/admin/duplicates"

    first, second, after = (edition.browser.get(address, params={"page": page}).text for page in (1, 2, 9))

    assert links(edition.browser.get(address).text) == links(first) == [media_ids[0], media_ids[2]]
    assert links(second) == links(after) == [media_ids[4], media_ids[6]]
    # Above and below the table, an arrow each way
    assert neighbours(first) == [("?page=2", "next")] * 2
    assert neighbours(second) == neighbours(after) == [("?page=1", "prev")] * 2
    assert (greyed_out(first), greyed_out(second)) == (["Previous page"] * 2, ["Next page"] * 2)
    assert found(second) == "4" and second.count("Page 2/2") == 2
    assert edition.browser.get(address, params={"page": 0}).status_code == 422

    back = [re.findall(r'back" href="([^"]+)"', edition.browser.get(f"{address}/{one}").text) for one in media_ids[::2]]
    assert back == [[address], [address], [f"{address}?page=2"], [f"{address}?page=2"]]


def test_shows_a_set_side_by_side(edition: Edition, media_ids: list[int]) -> None:
    a, b, c = media_ids[:3]
    find(edition.browser, (a, b, 0.99), (b, c, 0.98))

    for media_id in (a, b, c):  # whichever of them the address names
        page = edition.browser.get(f"/admin/duplicates/{media_id}").text

        assert re.findall(r'<img src="/admin/duplicates/media/(\d+)/file"', page) == [str(a), str(b), str(c)]

    assert current_section(page) == "Duplicates"
    assert re.findall(r"<h2>(\w+\.jpg)</h2>", page) == ["red.jpg", "green.jpg", "blue.jpg"]
    assert "3 duplicates, 99% alike" in page and f"{1000 - a} × 500" in page
    assert '<body class="with-sidebar wide">' in page
    assert neighbours(page) == [] and greyed_out(page) == ["Previous", "Next"]


def test_leads_from_set_to_set(edition: Edition, media_ids: list[int]) -> None:
    a, b, c, d, e, f = media_ids[:6]
    find(edition.browser, (a, b, 1.0), (c, d, 0.99), (e, f, 0.98))

    pages = [edition.browser.get(f"/admin/duplicates/{media_id}").text for media_id in (a, c, e)]

    assert neighbours(pages[0]) == [(f"/{c}", "next")]
    assert neighbours(pages[1]) == [(f"/{a}", "prev"), (f"/{e}", "next")]
    assert neighbours(pages[2]) == [(f"/{c}", "prev")]
    assert [greyed_out(page) for page in pages] == [["Previous"], [], ["Next"]]
    assert "2 of 3" in pages[1]


def test_a_video_has_a_player_and_its_length(edition: Edition, media_ids: list[int]) -> None:
    photo, video = media_ids[:2]
    find(edition.browser, (photo, video, 0.99))
    make_video(edition.browser, video)

    page = edition.browser.get(f"/admin/duplicates/{photo}").text

    assert f'<video src="/admin/duplicates/media/{video}/file"' in page
    assert f'poster="/admin/duplicates/media/{video}/thumbnail?size=1024"' in page
    assert re.findall(r"<dt>Length</dt><dd>([^<]+)</dd>", page) == ["0:02"]


def test_what_browsers_do_not_show_has_a_large_thumbnail(edition: Edition, media_ids: list[int]) -> None:
    first, second = media_ids[:2]
    find(edition.browser, (first, second, 0.99))
    with edition.browser.app.state.database.session() as session:
        session.execute(update(MediaItem).where(MediaItem.id == first).values(mime_type="image/tiff"))
        session.commit()

    page = edition.browser.get(f"/admin/duplicates/{first}").text

    assert f'<img src="/admin/duplicates/media/{first}/thumbnail?size=1024"' in page
    assert f'<img src="/admin/duplicates/media/{second}/file"' in page


def test_one_without_duplicates_has_no_page(edition: Edition, media_ids: list[int]) -> None:
    find(edition.browser, (media_ids[0], media_ids[1], 0.99))

    response = edition.browser.get(f"/admin/duplicates/{media_ids[2]}")

    assert response.status_code == 404 and "has no duplicates any more" in response.text


def test_the_files_are_for_the_admin_and_not_of_deleted_media(
    edition: Edition, app_user: dict[str, str], media_ids: list[int]
) -> None:
    browser = edition.browser
    kept, deleted = media_ids[:2]
    browser.post("/api/v1/media/bulk-delete", json={"item_ids": [deleted]}, headers=app_user)

    file = browser.get(f"/admin/duplicates/media/{kept}/file")
    assert (file.status_code, file.content) == (200, jpeg_bytes("red", (8, 8)))
    assert file.headers["cache-control"] == "private, no-store"
    thumbnail = browser.get(f"/admin/duplicates/media/{kept}/thumbnail")
    assert (thumbnail.status_code, thumbnail.headers["content-type"]) == (200, "image/webp")
    assert browser.get(f"/admin/duplicates/media/{kept}/thumbnail", params={"size": 300}).status_code == 404
    for name in ("file", "thumbnail"):
        assert browser.get(f"/admin/duplicates/media/{deleted}/{name}").status_code == 404

    browser.cookies.clear()  # logged out
    for path in ("", f"/{kept}", f"/media/{kept}/file", f"/media/{kept}/thumbnail"):
        response = browser.get(f"/admin/duplicates{path}", headers=app_user, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].startswith("/admin/login")


# The decisions


def decide(browser: TestClient, media_id: int, action: str, shown: Iterable[int] | None = None) -> Response:
    """Presses a picture's button, on its page as it is now or with these pictures shown"""
    if shown is None:
        page = browser.get(f"/admin/duplicates/{media_id}").text
        [button] = re.findall(rf'formaction="(/admin/duplicates/{media_id}/{action})"', page)
        shown = dict.fromkeys(re.findall(r'name="shown" value="(\d+)"', page))
    else:
        button = f"/admin/duplicates/{media_id}/{action}"

    return post(browser, button, shown=[str(one) for one in shown])


def sets(browser: TestClient) -> list[list[int]]:
    return [one.item_ids for one in browser.app.state.duplicates.list_sets()]


def variants(browser: TestClient, media_id: int) -> list[int]:
    return browser.app.state.variants.variants_of(media_id_of(browser.app.state.database, media_id), Restrictions([]))


def message(browser: TestClient, response: Response) -> str:
    """What the page opened next says about the decision"""
    page = browser.get(response.headers["location"]).text
    [text] = re.findall(r'<div class="success decided" role="status">\s*<span>(.*?)</span>', page, re.DOTALL)
    return re.sub(r"<[^>]+>", "", text)


def test_each_picture_has_its_buttons(edition: Edition, media_ids: list[int]) -> None:
    find(edition.browser, (media_ids[0], media_ids[1], 0.99))

    page = edition.browser.get(f"/admin/duplicates/{media_ids[0]}").text

    names = ["Merge into This One", "Link as Variants, This One First", "Not a Duplicate", "Remove"]
    assert re.findall(r'<button type="submit" class="icon-button[^"]*"[^>]*\stitle="([^"]+)"', page) == names * 2
    assert 'aria-label="Remove: green.jpg"' in page
    assert "decided" not in page.split("</style>")[1]


def test_removes_one_at_once_and_opens_the_next(
    edition: Edition, app_user: dict[str, str], media_ids: list[int]
) -> None:
    a, b, c, d = media_ids[:4]
    find(edition.browser, (a, b, 1.0), (c, d, 0.99))

    response = decide(edition.browser, b, "remove")

    assert (response.status_code, response.headers["location"]) == (
        303, f"/admin/duplicates/{c}?done=removed&media={b}"
    )
    assert message(edition.browser, response) == "green.jpg is in Recovery."
    assert sets(edition.browser) == [[c, d]]
    [deletion] = edition.browser.app.state.deletions.list_deletions()
    assert (deletion.username, [item.id for item in deletion.items]) == ("admin_user", [b])
    assert edition.browser.get(f"/api/v1/items/{a}", headers=app_user).status_code == 200
    assert decide(edition.browser, a, "remove", [a, b]).status_code == 404  # the only one left stays
    assert edition.browser.get(f"/api/v1/items/{a}", headers=app_user).status_code == 200


def test_stays_with_a_set_while_it_has_duplicates(edition: Edition, media_ids: list[int]) -> None:
    """Though it moves down the list, as the two most alike are no longer both in it"""
    a, b, c, d, e, f, g = media_ids[:7]
    find(edition.browser, (a, b, 1.0), (c, d, 0.995), (f, g, 0.99), (d, e, 0.98))

    response = decide(edition.browser, c, "remove")

    assert sets(edition.browser) == [[a, b], [f, g], [d, e]]
    assert response.headers["location"] == f"/admin/duplicates/{d}?done=removed&media={c}"


@pytest.mark.parametrize("place", [0, 1, 2])
def test_opens_the_set_after_it(edition: Edition, media_ids: list[int], place: int) -> None:
    pairs = list(zip(media_ids[::2], media_ids[1::2]))
    find(edition.browser, *((first, second, 1 - number / 1000) for number, (first, second) in enumerate(pairs)))

    response = decide(edition.browser, pairs[place][0], "different")

    assert response.headers["location"].startswith(f"/admin/duplicates/{pairs[place + 1][0]}?")


def test_opens_the_last_set_after_the_end_and_the_list_after_all(edition: Edition, media_ids: list[int]) -> None:
    a, b, c, d = media_ids[:4]
    find(edition.browser, (a, b, 1.0), (c, d, 0.99))

    first, second = decide(edition.browser, d, "remove"), decide(edition.browser, a, "remove")

    assert first.headers["location"] == f"/admin/duplicates/{a}?done=removed&media={d}"
    assert second.headers["location"] == f"/admin/duplicates?done=removed&media={a}"
    assert message(edition.browser, second) == "red.jpg is in Recovery."
    assert "No duplicates found." in edition.browser.get("/admin/duplicates").text


def test_links_the_set_with_the_chosen_one_first(edition: Edition, media_ids: list[int]) -> None:
    a, b, c, d, e = media_ids[:5]
    find(edition.browser, (a, b, 1.0), (b, c, 1.0), (d, e, 0.99))

    response = decide(edition.browser, b, "link")

    assert response.headers["location"] == f"/admin/duplicates/{d}?done=linked&media={b}"
    assert message(edition.browser, response) == "green.jpg is the first of its variants."
    assert variants(edition.browser, a) == [b, a, c]
    assert sets(edition.browser) == [[d, e]]


def test_says_why_a_set_cannot_be_linked(edition: Edition, media_ids: list[int]) -> None:
    a, b = media_ids[:2]
    find(edition.browser, (a, b, 1.0))
    for media_id, author in ((a, "first_artist"), (b, "second_artist")):
        edition.browser.app.state.media.change_tags(media_id, [f"author:{author}"], [], Restrictions([]))

    response = decide(edition.browser, a, "link")

    assert response.status_code == 409 and response.headers["content-type"].startswith("text/html")
    assert "Variants have the same author." in response.text
    assert sets(edition.browser) == [[a, b]]


def test_one_is_different_from_all_others_until_undone(edition: Edition, media_ids: list[int]) -> None:
    a, b, c = media_ids[:3]
    find(edition.browser, (a, b, 1.0), (b, c, 0.99), (a, c, 0.98))

    response = decide(edition.browser, c, "different")

    assert response.headers["location"] == f"/admin/duplicates/{a}?done=different&media={c}"
    assert message(edition.browser, response) == "blue.jpg is not a duplicate."
    assert sets(edition.browser) == [[a, b]]
    address = f"/admin/duplicates/{c}/different/undo"
    assert f'action="{address}"' in edition.browser.get(response.headers["location"]).text

    undone = post(edition.browser, address)

    assert (undone.status_code, undone.headers["location"]) == (303, f"/admin/duplicates/{c}")
    assert sets(edition.browser) == [[a, b, c]]
    assert post(edition.browser, address).status_code == 404


@pytest.mark.parametrize("action", ["merge", "link", "different"])
def test_decides_only_about_what_the_page_showed(edition: Edition, media_ids: list[int], action: str) -> None:
    """The tagger may find more, or one may be deleted, while the page is open."""
    a, b, c, d = media_ids[:4]
    find(edition.browser, (a, b, 1.0), (b, c, 0.99))

    assert decide(edition.browser, a, action, [a, d]).status_code == 409
    assert sets(edition.browser) == [[a, b, c]]
    decide(edition.browser, a, action, [a, b, d])

    assert variants(edition.browser, a) == ([a, b] if action == "link" else [a])
    assert c not in [item.id for one in edition.browser.app.state.deletions.list_deletions() for item in one.items]
    assert sets(edition.browser) == ([] if action == "merge" else [[b, c]])


def test_the_message_goes_once_it_is_no_longer_so(edition: Edition, media_ids: list[int]) -> None:
    address = f"/admin/duplicates?done=removed&media={media_ids[0]}"  # not deleted, e.g. brought back

    page = edition.browser.get(address).text

    assert 'role="status"' not in page
    assert edition.browser.get("/admin/duplicates?done=other&media=1").status_code == 422


def test_the_standard_edition_decides_nothing(admin_browser: TestClient) -> None:
    for action in ("merge", "remove", "link", "different", "different/undo"):
        assert post(admin_browser, f"/admin/duplicates/1/{action}", shown=["1", "2"]).status_code == 404


def tag_texts(browser: TestClient, media_id: int) -> list[str]:
    return [str(tag) for tag in browser.app.state.media.get_media(media_id).tags]


def test_merges_the_others_into_the_chosen_one(
    edition: Edition, app_user: dict[str, str], media_ids: list[int]
) -> None:
    browser = edition.browser
    a, b, c, d, e = media_ids[:5]
    find(browser, (a, b, 1.0), (b, c, 1.0), (d, e, 0.99))
    change_tags(browser, app_user, a, ["sea", "album:trip"])
    browser.app.state.variants.link([a, media_ids[6]], Restrictions([]))

    response = decide(browser, b, "merge")

    assert (response.status_code, response.headers["location"]) == (303, f"/admin/duplicates/{d}?done=merged&media={b}")
    assert message(browser, response) == "The others are merged into green.jpg and are in Recovery."
    assert {"general:sea", "album:trip"} <= set(tag_texts(browser, b))
    assert variants(browser, b) == [b, media_ids[6]]
    [deletion] = browser.app.state.deletions.list_deletions()
    assert ({item.id for item in deletion.items}, deletion.username) == ({a, c}, "admin_user")


def test_asks_which_value_to_keep(edition: Edition, app_user: dict[str, str], media_ids: list[int]) -> None:
    browser = edition.browser
    a, b = media_ids[:2]
    find(browser, (a, b, 1.0))
    change_tags(browser, app_user, b, ["rating:private"])

    question = decide(browser, a, "merge")

    assert question.status_code == 200 and "Merge into red.jpg" in question.text
    assert re.findall(r'name="value-rating" value="([^"]+)"( checked)?>', question.text) == [
        ("rating:private", " checked"), ("rating:public", "")
    ]
    having = re.findall(r"<label>.*?/media/(\d+)/thumbnail.*?</label>", question.text, re.DOTALL)
    assert having == [str(b), str(a)]
    shown = re.findall(r'name="shown" value="(\d+)"', question.text)
    address = f"/admin/duplicates/{a}/merge"
    assert f'action="{address}"' in question.text
    assert browser.app.state.deletions.list_deletions() == []

    assert post(browser, address, shown=shown, **{"value-rating": "rating:other"}).status_code == 200  # asks again
    answer = post(browser, address, shown=shown, **{"value-rating": "rating:public"})

    assert answer.status_code == 303
    assert "rating:public" in tag_texts(browser, a) and sets(browser) == []


def test_says_why_tags_cannot_be_merged(edition: Edition, app_user: dict[str, str], media_ids: list[int]) -> None:
    browser = edition.browser
    a, b = media_ids[:2]
    find(browser, (a, b, 1.0))
    tags = browser.app.state.tags
    tags.create_namespace("form", single_value=True)
    change_tags(browser, app_user, a, ["form:ink"])
    change_tags(browser, app_user, b, ["form:pencil", "drawing"])
    tags.add_implication(tags.parse_tag("drawing"), tags.parse_tag("form:pencil"))

    response = post(
        browser, f"/admin/duplicates/{a}/merge", shown=[str(a), str(b)], **{"value-form": "form:ink"}
    )

    assert response.status_code == 409 and "form:ink cannot be kept" in response.text
    assert sets(browser) == [[a, b]]
