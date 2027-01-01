# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re

import pytest
from fastapi.testclient import TestClient

from photobook_db.services.auth import AuthService, Role, UserInfo, UserLimits

from ..helpers import PASSWORD, restrict
from .conftest import post
from .test_menu import current_section

NEW_PASSWORD = "a brand new password"
BACK_BUTTON = '<a class="button back" href="/admin/users" aria-label="Back to all users">'


@pytest.fixture
def admin_user(auth: AuthService) -> UserInfo:
    return auth.list_users()[0]  # the admin the browser is logged in as


@pytest.fixture
def restricted_user(auth: AuthService) -> UserInfo:
    return auth.create_user("restricted_user", PASSWORD)


def restricted_terms(browser: TestClient, user: UserInfo) -> list[str]:
    return list(browser.app.state.access.limits(user.id).restricted_tags)


def logs_in_with_api(browser: TestClient, username: str, password: str) -> bool:
    login = {"username": username, "password": password, "device_name": "laptop"}
    return browser.post("/api/v1/auth/tokens", json=login).status_code == 201


def test_lists_users_with_their_restricted_tags(admin_browser: TestClient, restricted_user: UserInfo) -> None:
    restrict(admin_browser.app.state, restricted_user.id, ["rating:private", "general:draft"])

    page = admin_browser.get("/admin/users").text

    assert current_section(page) == "Users"
    assert '<a class="button" href="/admin/users/new">+ Add New User</a>' in page
    assert f'<a href="/admin/users/{restricted_user.id}">restricted_user</a>' in page
    assert "<code>general:draft</code>" in page
    assert re.findall(r"<td>(?:<span[^>]*>)?(public|every rating)", page) == ["every rating", "public"]  # admin_user


@pytest.mark.parametrize(
    "search, shown", [("RE", ["restricted_user"]), ("", ["admin_user", "restricted_user"]), ("nobody", [])]
)
def test_searches_by_username(
    admin_browser: TestClient, auth: AuthService, restricted_user: UserInfo, search: str, shown: list[str]
) -> None:
    page = admin_browser.get("/admin/users", params={"search": search}).text

    assert [user.username for user in auth.list_users() if f">{user.username}</a>" in page] == shown
    assert f'value="{search}"' in page
    assert ("No username contains" in page) == (shown == [])


def test_creates_a_standard_user_with_restricted_tags(admin_browser: TestClient, auth: AuthService) -> None:
    new_user_page = admin_browser.get("/admin/users/new").text
    assert "New accounts are standard users" in new_user_page
    assert BACK_BUTTON in new_user_page

    response = post(admin_browser, "/admin/users/new", username="Restricted_User", password=PASSWORD,
                    password_repeated=PASSWORD, max_rating="public", restricted_tags="general:draft\n\n character:* \n")

    restricted_user = next(user for user in auth.list_users() if user.username == "restricted_user")
    assert (response.status_code, response.headers["location"]) == (
        303, f"/admin/users/{restricted_user.id}?saved=true"
    )
    assert restricted_user.role == Role.USER
    assert restricted_terms(admin_browser, restricted_user) == ["character:*", "general:draft"]
    assert admin_browser.app.state.access.limits(restricted_user.id).max_rating == "public"
    assert not restricted_user.may_delete_media  # unless ticked
    assert logs_in_with_api(admin_browser, "restricted_user", PASSWORD)


def test_creates_a_user_who_may_delete(admin_browser: TestClient, auth: AuthService) -> None:
    assert 'name="may_delete_media"' in admin_browser.get("/admin/users/new").text

    post(admin_browser, "/admin/users/new", username="restricted_user", password=PASSWORD, password_repeated=PASSWORD,
         may_delete_media="true")

    assert next(user for user in auth.list_users() if user.username == "restricted_user").may_delete_media


@pytest.mark.parametrize(
    "fields, status, message",
    [
        ({"password_repeated": "something else"}, 422, "The two passwords differ."),
        (
            {"restricted_tags": "general:draft\n-general:photo"}, 422,
            "Restricted tag “-general:photo”: One tag, e.g. general:draft",
        ),
        ({"restricted_tags": "rating:private"}, 422, "“rating:private”: Ratings are limited by the highest rating."),
        ({"restricted_tags": "general:draft\nalbum:trip"}, 422, "“album:trip”: There is no such album."),
        ({"restricted_tags": "meta:in_album"}, 422, "“meta:in_album”: This one is only for searching."),
        ({"max_rating": "secret"}, 422, "Highest rating: One of: public, private"),
        ({"username": "admin_user"}, 409, "Username is taken."),
        ({"username": "no spaces"}, 422, "Username: 1 to"),
    ],
    ids=[
        "passwords differ", "invalid tag", "a rating", "unknown album", "search only", "unknown rating",
        "taken username", "invalid username",
    ],
)
def test_new_user_that_cannot_be_created_shows_why(
    admin_browser: TestClient, auth: AuthService, fields: dict[str, str], status: int, message: str
) -> None:
    form = {"username": "restricted_user", "password": PASSWORD, "password_repeated": PASSWORD,
            "restricted_tags": "general:draft"} | fields

    response = post(admin_browser, "/admin/users/new", **form)

    assert response.status_code == status
    assert message in response.text
    assert f'value="{form["username"]}"' in response.text
    assert [user.username for user in auth.list_users()] == ["admin_user"]


def test_shows_a_user(admin_browser: TestClient, restricted_user: UserInfo) -> None:
    restrict(admin_browser.app.state, restricted_user.id, ["rating:private", "general:draft", "character:*"])

    page = admin_browser.get(f"/admin/users/{restricted_user.id}").text

    assert 'name="username" required autocomplete="off" value="restricted_user"' in page
    assert ">character:*\ngeneral:draft</textarea>" in page
    options = re.findall(r'<option value="(\w*)"( selected)?>([^<]+)</option>', page)
    assert options == [
        ("", "", "Every rating"), ("public", " selected", "Only public"), ("private", "", "Up to private")
    ]
    assert current_section(page) == "Users"
    assert BACK_BUTTON in page


def test_unknown_user_is_a_404_page(admin_browser: TestClient) -> None:
    response = admin_browser.get("/admin/users/999")

    assert response.status_code == 404
    assert "This user does not exist" in response.text


def test_renames_and_changes_restricted_tags_but_keeps_the_password(
    admin_browser: TestClient, auth: AuthService, restricted_user: UserInfo
) -> None:
    response = post(
        admin_browser, f"/admin/users/{restricted_user.id}", username="Username", restricted_tags="general:draft"
    )

    assert response.headers["location"] == f"/admin/users/{restricted_user.id}?saved=true"
    assert auth.get_user(restricted_user.id).username == "username"
    assert restricted_terms(admin_browser, restricted_user) == ["general:draft"]
    assert logs_in_with_api(admin_browser, "username", PASSWORD)


def test_gives_and_takes_the_delete_permission(
    admin_browser: TestClient, auth: AuthService, restricted_user: UserInfo
) -> None:
    page = admin_browser.get(f"/admin/users/{restricted_user.id}").text
    assert '<input type="checkbox" name="may_delete_media" value="true">' in page  # not ticked

    post(admin_browser, f"/admin/users/{restricted_user.id}", username="restricted_user", may_delete_media="true")

    assert auth.get_user(restricted_user.id).may_delete_media
    page = admin_browser.get(f"/admin/users/{restricted_user.id}").text
    assert '<input type="checkbox" name="may_delete_media" value="true" checked>' in page

    post(admin_browser, f"/admin/users/{restricted_user.id}", username="restricted_user")  # unticked: not sent

    assert not auth.get_user(restricted_user.id).may_delete_media


def test_empty_fields_lift_the_limits(admin_browser: TestClient, restricted_user: UserInfo) -> None:
    restrict(admin_browser.app.state, restricted_user.id, ["rating:private", "general:draft"])

    path = f"/admin/users/{restricted_user.id}"
    post(admin_browser, path, username="restricted_user", max_rating="", restricted_tags="")

    assert admin_browser.app.state.access.limits(restricted_user.id) == UserLimits()


def test_new_password_replaces_the_old_one(
    admin_browser: TestClient, auth: AuthService, restricted_user: UserInfo
) -> None:
    auth.create_token("restricted_user", PASSWORD, "laptop")

    post(admin_browser, f"/admin/users/{restricted_user.id}", username="restricted_user", password=NEW_PASSWORD,
         password_repeated=NEW_PASSWORD)

    assert auth.list_tokens(restricted_user.id) == []
    assert not logs_in_with_api(admin_browser, "restricted_user", PASSWORD)
    assert logs_in_with_api(admin_browser, "restricted_user", NEW_PASSWORD)


def test_invalid_change_shows_why_and_changes_nothing(
    admin_browser: TestClient, auth: AuthService, restricted_user: UserInfo
) -> None:
    response = post(
        admin_browser, f"/admin/users/{restricted_user.id}", username="admin_user", restricted_tags="general:draft"
    )

    assert response.status_code == 409
    assert "Username is taken." in response.text
    assert ">general:draft</textarea>" in response.text
    assert '<input type="checkbox" name="may_delete_media" value="true">' in response.text  # as it was sent
    assert (auth.get_user(restricted_user.id).username, restricted_terms(admin_browser, restricted_user)) == (
        "restricted_user", []
    )


def test_admin_has_no_restricted_tags_and_cannot_be_removed(admin_browser: TestClient, admin_user: UserInfo) -> None:
    page = admin_browser.get(f"/admin/users/{admin_user.id}").text

    assert 'name="restricted_tags"' not in page
    assert 'name="may_delete_media"' not in page
    assert "The admin account cannot be removed." in page
    assert '<button type="button" class="danger" disabled>Remove User</button>' in page


def test_admin_can_be_renamed_and_stays_logged_in(
    admin_browser: TestClient, auth: AuthService, admin_user: UserInfo
) -> None:
    post(admin_browser, f"/admin/users/{admin_user.id}", username="boss")

    assert auth.get_user(admin_user.id).username == "boss"
    assert admin_browser.get("/admin/users", follow_redirects=False).status_code == 200


def test_admin_cannot_be_removed(admin_browser: TestClient, auth: AuthService, admin_user: UserInfo) -> None:
    response = post(admin_browser, f"/admin/users/{admin_user.id}/delete")

    assert response.status_code == 409
    assert "The admin account cannot be deleted." in response.text
    assert auth.list_users() == [admin_user]


def test_lists_and_logs_out_a_device(admin_browser: TestClient, auth: AuthService, restricted_user: UserInfo) -> None:
    laptop = auth.create_token("restricted_user", PASSWORD, "laptop").info
    assert "laptop" in admin_browser.get(f"/admin/users/{restricted_user.id}").text

    response = post(admin_browser, f"/admin/users/{restricted_user.id}/devices/{laptop.id}/revoke")

    assert (response.status_code, response.headers["location"]) == (303, f"/admin/users/{restricted_user.id}")
    assert auth.list_tokens(restricted_user.id) == []


def test_another_users_device_cannot_be_logged_out(
    admin_browser: TestClient, auth: AuthService, admin_user: UserInfo, restricted_user: UserInfo
) -> None:
    [web_login] = auth.list_tokens(admin_user.id)

    response = post(admin_browser, f"/admin/users/{restricted_user.id}/devices/{web_login.id}/revoke")

    assert response.status_code == 404
    assert [token.id for token in auth.list_tokens(admin_user.id)] == [web_login.id]


def test_removes_a_user_after_asking(admin_browser: TestClient, auth: AuthService, restricted_user: UserInfo) -> None:
    assert f'<form method="get" action="/admin/users/{restricted_user.id}/delete">' in admin_browser.get(
        f"/admin/users/{restricted_user.id}"
    ).text
    assert "Remove user restricted_user?" in admin_browser.get(f"/admin/users/{restricted_user.id}/delete").text

    response = post(admin_browser, f"/admin/users/{restricted_user.id}/delete")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/users?deleted=true")
    assert [user.username for user in auth.list_users()] == ["admin_user"]
