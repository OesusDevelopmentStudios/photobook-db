# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.auth import UserLimits
from photobook_db.services.tags import TagsService

from ..helpers import PASSWORD
from .conftest import post
from .test_menu import current_section

ORDER = "/admin/ratings/order"


@pytest.fixture
def ratings(admin_browser: TestClient, tags: TagsService) -> TagsService:
    """public, private, family"""
    admin_browser.app.state.tag_admin.create_tag("rating:family")
    return tags


def names(tags: TagsService) -> list[str]:
    return [rating.name for rating in tags.ratings()]


def add_user(browser: TestClient, username: str, max_rating: str | None) -> None:
    browser.app.state.auth.create_user(username, PASSWORD, limits=UserLimits((), max_rating))


def test_lists_the_ratings_in_their_order_with_whose_highest_they_are(
    admin_browser: TestClient, ratings: TagsService
) -> None:
    add_user(admin_browser, "kid", "public")
    add_user(admin_browser, "sample_user", "public")

    page = admin_browser.get("/admin/ratings").text

    assert current_section(page) == "Ratings"
    assert re.findall(r'name="rating" value="(\w+)"', page) == ["public", "private", "family"]
    assert "<td>kid, sample_user</td>" in page
    assert re.search(r'name="up" value="public"[^>]* disabled>', page)
    assert re.search(r'name="down" value="family"[^>]* disabled>', page)


def test_media_tags_leave_the_ratings_to_their_page(admin_browser: TestClient) -> None:
    assert "rating:" not in admin_browser.get("/admin/namespaces").text

    response = admin_browser.get("/admin/namespaces/rating/tags", follow_redirects=False)

    assert (response.status_code, response.headers["location"]) == (303, "/admin/ratings")
    page = admin_browser.get("/admin/namespaces/rating/tags/public").text
    assert current_section(page) == "Ratings" and 'href="/admin/ratings" aria-label="Back to the ratings"' in page


def test_adds_the_strictest_rating(admin_browser: TestClient, ratings: TagsService) -> None:
    response = post(admin_browser, "/admin/ratings", name="Secret")

    assert response.headers["location"] == "/admin/ratings?added=secret"
    assert "<code>secret</code> has been added as the strictest rating." in (
        admin_browser.get(response.headers["location"]).text
    )
    assert names(ratings) == ["public", "private", "family", "secret"]

    again = post(admin_browser, "/admin/ratings", name="secret")

    assert again.status_code == 409 and 'value="secret" aria-label="New rating"' in again.text


@pytest.mark.parametrize(
    ("fields", "order"),
    [
        ({"rating": ["family", "public", "private"]}, ["family", "public", "private"]),  # dragged
        ({"rating": ["public", "private", "family"], "up": "family"}, ["public", "family", "private"]),
        ({"rating": ["public", "private", "family"], "down": "public"}, ["private", "public", "family"]),
        ({"rating": ["public", "private", "family"], "up": "public"}, ["public", "private", "family"]),
    ],
    ids=["dragged", "up", "down", "up from the top"],
)
def test_orders_the_ratings(
    admin_browser: TestClient, ratings: TagsService, fields: dict[str, str | list[str]], order: list[str]
) -> None:
    add_user(admin_browser, "sample_user", None)  # sees every rating in any order

    response = post(admin_browser, ORDER, **fields)

    assert (response.status_code, response.headers["location"]) == (303, "/admin/ratings")
    assert names(ratings) == order


def test_asks_before_a_user_would_see_more(admin_browser: TestClient, ratings: TagsService) -> None:
    add_user(admin_browser, "kid", "public")
    add_user(admin_browser, "sample_user", "private")
    order = ["public", "family", "private"]

    page = post(admin_browser, ORDER, rating=order).text

    assert "<td>sample_user</td><td><code>family</code> </td>" in page
    assert "kid" not in page  # sees no more than before
    assert names(ratings) == ["public", "private", "family"]

    post(admin_browser, ORDER, rating=order, confirmed="true")

    assert names(ratings) == order


def test_asks_nothing_when_users_see_less(admin_browser: TestClient, ratings: TagsService) -> None:
    add_user(admin_browser, "sample_user", "private")

    response = post(admin_browser, ORDER, rating=["private", "public", "family"])

    assert response.status_code == 303
    assert names(ratings) == ["private", "public", "family"]


@pytest.mark.parametrize("confirmed", ["false", "true"])
@pytest.mark.parametrize("order", [["private", "public"], ["public", "private", "gone"], ["public"] * 3])
def test_an_order_of_other_ratings_changes_nothing(
    admin_browser: TestClient, ratings: TagsService, order: list[str], confirmed: str
) -> None:
    response = post(admin_browser, ORDER, rating=order, confirmed=confirmed)

    assert response.status_code == 409 and "The ratings have changed." in response.text
    assert names(ratings) == ["public", "private", "family"]


def test_a_rename_comes_back_to_the_ratings(admin_browser: TestClient, ratings: TagsService) -> None:
    path = "/admin/namespaces/rating/tags/private/rename"

    response = post(admin_browser, path, new_tag="closed")

    assert response.headers["location"] == "/admin/ratings?search=&renamed=rating%3Aclosed"
    assert "The rating is now <code>rating:closed</code>." in admin_browser.get(response.headers["location"]).text
    assert names(ratings) == ["public", "closed", "family"]

    refused = post(admin_browser, "/admin/namespaces/rating/tags/closed/rename", new_tag="a|b")

    assert refused.status_code == 422 and "<h1>Value <code>rating:closed</code></h1>" in refused.text
