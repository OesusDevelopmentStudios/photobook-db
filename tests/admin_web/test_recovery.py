# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The Recovery tab: what users deleted in the app, with Undo."""

import io
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from PIL import Image
from sqlalchemy import update

from photobook_db.admin_web.recovery import time_left
from photobook_db.db.models import Deletion, MediaItem
from photobook_db.services.auth import Role
from photobook_db.services.media import DeletionInfo

from ..helpers import PASSWORD, jpeg_bytes, make_video, upload, upload_jpeg
from .conftest import post
from .test_menu import current_section

DELETED_AT = datetime(2026, 12, 1, 9, 30)
COLOURS = ("red", "green", "blue", "teal", "navy", "olive", "maroon", "purple")


def log_in_app(client: TestClient) -> dict[str, str]:
    """A user of the app who may delete, next to the admin's browser session"""
    client.app.state.auth.create_user("restricted_user", PASSWORD, Role.USER, may_delete_media=True)
    login = {"username": "restricted_user", "password": PASSWORD, "device_name": "t"}
    return {"Authorization": f"Bearer {client.post('/api/v1/auth/tokens', json=login).json()['token']}"}


@pytest.fixture
def app_user(admin_browser: TestClient) -> dict[str, str]:
    return log_in_app(admin_browser)


def upload_to_trip(client: TestClient, headers: dict[str, str], colour: str) -> int:
    return upload_jpeg(client, headers, colour, ["album:trip"])


def delete(client: TestClient, headers: dict[str, str], media_ids: list[int]) -> None:
    response = client.post("/api/v1/media/bulk-delete", json={"media_ids": media_ids}, headers=headers)
    assert response.status_code == 200


def deletion_ids(page: str) -> list[int]:
    return [int(found) for found in re.findall(r'href="/admin/recovery/(\d+)/undo"', page)]


def thumbnails(page: str) -> list[int]:
    return [int(found) for found in re.findall(r'<img\s+src="/admin/recovery/media/(\d+)/thumbnail"', page)]


def linked_media(page: str) -> list[int]:
    return [int(found) for found in re.findall(r'<a href="/admin/recovery/media/(\d+)"', page)]


def test_says_when_nothing_is_deleted(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/recovery").text

    assert current_section(page) == "Recovery"
    assert "Nothing is deleted." in page


def test_lists_each_deletion_with_a_few_thumbnails(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    media_ids = [upload_to_trip(admin_browser, app_user, colour) for colour in COLOURS]
    delete(admin_browser, app_user, media_ids)

    page = admin_browser.get("/admin/recovery").text

    assert len(thumbnails(page)) == 6 + 8  # the row's few, and each file in the list
    assert thumbnails(page) == media_ids[:6] + media_ids
    assert linked_media(page) == media_ids[:6] + media_ids
    assert "+2 more" in page
    assert "restricted_user" in page
    assert "6 days left" in page  # a moment after the deletion: not quite 7 any more
    assert "Show all 8 files" in page
    assert page.count('action="/admin/recovery/media/') == 8 and "maroon.jpg" in page


def test_a_single_file_needs_no_list(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    delete(admin_browser, app_user, [upload_to_trip(admin_browser, app_user, "red")])

    page = admin_browser.get("/admin/recovery").text

    assert "Show all" not in page and 'action="/admin/recovery/media/' not in page


def test_the_first_to_go_is_on_top(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    delete(admin_browser, app_user, [upload_to_trip(admin_browser, app_user, "red")])
    later = [upload_to_trip(admin_browser, app_user, colour) for colour in ("green", "blue")]
    delete(admin_browser, app_user, later)
    oldest, newest = admin_browser.app.state.deletions.list_deletions()

    assert deletion_ids(admin_browser.get("/admin/recovery").text) == [oldest.id, newest.id]


def test_brings_back_one_file_and_leaves_the_rest(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    first, second = upload_to_trip(admin_browser, app_user, "red"), upload_to_trip(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [first, second])

    response = post(admin_browser, f"/admin/recovery/media/{first}/undo")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/recovery?undone=1")
    assert "1 photo or video is back." in admin_browser.get(response.headers["location"]).text
    assert admin_browser.get(f"/api/v1/media/{first}", headers=app_user).status_code == 200
    assert admin_browser.get(f"/api/v1/media/{second}", headers=app_user).status_code == 404
    assert post(admin_browser, f"/admin/recovery/media/{first}/undo").status_code == 404


def test_a_thumbnail_is_for_the_admin_and_deleted_media_only(
    admin_browser: TestClient, app_user: dict[str, str]
) -> None:
    kept, deleted = upload_to_trip(admin_browser, app_user, "red"), upload_to_trip(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [deleted])

    thumbnail = admin_browser.get(f"/admin/recovery/media/{deleted}/thumbnail")
    assert (thumbnail.status_code, thumbnail.headers["content-type"]) == (200, "image/webp")
    assert admin_browser.get(f"/admin/recovery/media/{kept}/thumbnail").status_code == 404
    assert admin_browser.get(f"/api/v1/media/{deleted}/thumbnail", headers=app_user).status_code == 404

    admin_browser.cookies.clear()  # logged out
    response = admin_browser.get(f"/admin/recovery/media/{deleted}/thumbnail", follow_redirects=False)
    assert response.status_code == 303


def test_a_missing_thumbnail_is_made_again(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    deleted = upload_to_trip(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [deleted])
    sha256 = admin_browser.app.state.deletions.get_deleted_media(deleted).sha256
    admin_browser.app.state.previews.delete_thumbnails(sha256)

    thumbnail = admin_browser.get(f"/admin/recovery/media/{deleted}/thumbnail")

    assert (thumbnail.status_code, thumbnail.headers["content-type"]) == (200, "image/webp")


def media_page(client: TestClient, media_id: int) -> str:
    response = client.get(f"/admin/recovery/media/{media_id}")
    assert response.status_code == 200
    return response.text


def stored_file(client: TestClient, media_id: int) -> Path:
    return client.app.state.storage.absolute_path(client.app.state.media.get_media(media_id).storage_path)


def neighbours(page: str) -> list[tuple[str, str]]:
    return re.findall(r'href="/admin/recovery/media/(\d+)" rel="(\w+)"', page)


def test_shows_a_deleted_photo_in_full(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    deleted = upload_to_trip(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [deleted])

    page = media_page(admin_browser, deleted)

    assert current_section(page) == "Recovery"
    assert "<h1>green.jpg</h1>" in page
    assert f'<img src="/admin/recovery/media/{deleted}/file"' in page and "<video" not in page
    assert "restricted_user" in page and "6 days left" in page and "8 × 8" in page
    assert neighbours(page) == [] and "1 of 1" not in page
    file = admin_browser.get(f"/admin/recovery/media/{deleted}/file")
    assert (file.status_code, file.headers["content-type"]) == (200, "image/jpeg")
    assert file.headers["content-disposition"].startswith("inline")
    assert file.headers["cache-control"] == "private, no-store"
    assert file.content == jpeg_bytes("green", (8, 8))


def test_a_deleted_video_has_a_player(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    deleted = upload_to_trip(admin_browser, app_user, "green")
    make_video(admin_browser, deleted)
    delete(admin_browser, app_user, [deleted])

    page = media_page(admin_browser, deleted)

    assert f'<video src="/admin/recovery/media/{deleted}/file"' in page
    assert f'poster="/admin/recovery/media/{deleted}/thumbnail?size=1024"' in page
    part = admin_browser.get(f"/admin/recovery/media/{deleted}/file", headers={"Range": "bytes=2-5"})
    assert (part.status_code, len(part.content)) == (206, 4)  # a player jumps


@pytest.mark.parametrize("mime_type", ["image/tiff", "image/jp2"])
def test_a_file_browsers_do_not_show_has_a_large_thumbnail(
    admin_browser: TestClient, app_user: dict[str, str], mime_type: str
) -> None:
    deleted = upload_to_trip(admin_browser, app_user, "green")
    with admin_browser.app.state.database.session() as session:
        session.execute(update(MediaItem).where(MediaItem.id == deleted).values(mime_type=mime_type))
        session.commit()
    delete(admin_browser, app_user, [deleted])

    page = media_page(admin_browser, deleted)

    assert f'<img src="/admin/recovery/media/{deleted}/thumbnail?size=1024"' in page
    assert f'href="/admin/recovery/media/{deleted}/file"' in page


def image_size(response: Response) -> tuple[int, int]:
    return Image.open(io.BytesIO(response.content)).size


def test_thumbnails_come_in_the_stored_sizes(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    photo = jpeg_bytes("green", (1500, 750))
    deleted = upload(admin_browser, app_user, photo, file_name="wide.jpg").json()["id"]
    delete(admin_browser, app_user, [deleted])
    address = f"/admin/recovery/media/{deleted}/thumbnail"

    assert image_size(admin_browser.get(address)) == (256, 128)
    assert image_size(admin_browser.get(address, params={"size": 1024})) == (1024, 512)
    assert admin_browser.get(address, params={"size": 300}).status_code == 404


def test_leads_through_what_was_deleted_together(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    first, second, third, other = (upload_to_trip(admin_browser, app_user, colour) for colour in COLOURS[:4])
    delete(admin_browser, app_user, [first, second, third])
    delete(admin_browser, app_user, [other])

    pages = [media_page(admin_browser, media_id) for media_id in (first, second, third)]

    assert neighbours(pages[0]) == [(str(second), "next")]
    assert neighbours(pages[1]) == [(str(first), "prev"), (str(third), "next")]
    assert neighbours(pages[2]) == [(str(second), "prev")]
    assert "2 of 3" in pages[1]
    greyed_out = [re.findall(r'class="secondary" disabled>(\w+)</button>', page) for page in pages]
    assert greyed_out == [["Previous"], [], ["Next"]]


def test_a_deleted_photo_is_for_the_admin_only(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    kept, deleted = upload_to_trip(admin_browser, app_user, "red"), upload_to_trip(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [deleted])

    for path in ("", "/file"):
        assert admin_browser.get(f"/admin/recovery/media/{kept}{path}").status_code == 404

    admin_browser.cookies.clear()  # logged out
    for path in ("", "/file"):
        for headers in ({}, app_user):
            response = admin_browser.get(
                f"/admin/recovery/media/{deleted}{path}", headers=headers, follow_redirects=False
            )
            assert response.status_code == 303 and response.headers["location"].startswith("/admin/login")


def test_undo_asks_first_then_brings_them_back(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    media_ids = [upload_to_trip(admin_browser, app_user, colour) for colour in COLOURS[:3]]
    delete(admin_browser, app_user, media_ids)
    (deletion_id,) = deletion_ids(admin_browser.get("/admin/recovery").text)

    question = admin_browser.get(f"/admin/recovery/{deletion_id}/undo").text
    assert "Bring back 3 photos and videos?" in question
    assert "restricted_user deleted" in question
    response = post(admin_browser, f"/admin/recovery/{deletion_id}/undo")

    assert (response.status_code, response.headers["location"]) == (303, "/admin/recovery?undone=3")
    assert "3 photos and videos are back." in admin_browser.get(response.headers["location"]).text
    assert all(
        admin_browser.get(f"/api/v1/media/{media_id}", headers=app_user).status_code == 200 for media_id in media_ids
    )
    albums = admin_browser.get("/api/v1/albums", headers=app_user).json()["items"]
    assert [(album["tag"], album["media_count"]) for album in albums] == [("trip", 3)]


def buttons(page: str) -> list[tuple[str, str]]:
    """What the buttons that show only an icon say when the mouse is over them, and to a screen reader"""
    return re.findall(r'class="icon-button[^"]*"[^>]*title="([^"]+)"\s+aria-label="([^"]+)"><svg', page)


def test_the_buttons_are_icons_that_say_what_they_do(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    first, second = upload_to_trip(admin_browser, app_user, "red"), upload_to_trip(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [first, second])

    whole = [("Bring Back…", "Bring Back…"), ("Delete Permanently…", "Delete Permanently…")]
    each = [
        button
        for name in ("red.jpg", "green.jpg")
        for button in (("Bring Back", f"Bring Back {name}"), ("Delete Permanently…", f"Delete {name} Permanently…"))
    ]
    assert buttons(admin_browser.get("/admin/recovery").text) == whole + each
    assert [title for title, _label in buttons(media_page(admin_browser, first))] == [
        "Bring Back", "Open File", "Delete Permanently…"
    ]


def wait_until_removed(file: Path) -> None:
    deadline = time.monotonic() + 10
    while file.exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def question(client: TestClient, address: str) -> tuple[str, dict[str, str]]:
    """The page that asks, and what its form sends"""
    page = client.get(address).text
    return page, {"created_at": re.findall(r'name="created_at" value="([^"]+)"', page)[0]}


def test_deletes_a_whole_deletion_for_good_after_asking(
    admin_browser: TestClient, app_user: dict[str, str]
) -> None:
    media_ids = [upload_to_trip(admin_browser, app_user, colour) for colour in COLOURS]
    kept = upload_jpeg(admin_browser, app_user, "white")
    delete(admin_browser, app_user, media_ids)
    delete(admin_browser, app_user, [kept])
    files = [stored_file(admin_browser, media_id) for media_id in (*media_ids, kept)]
    deletion_id = deletion_ids(admin_browser.get("/admin/recovery").text)[0]
    address = f"/admin/recovery/{deletion_id}/delete"
    assert f'href="{address}"' in admin_browser.get("/admin/recovery").text

    page, form = question(admin_browser, address)
    assert "Delete 8 photos and videos permanently?" in page
    assert len(thumbnails(page)) == 6 and "+2 more" in page
    assert all(file.exists() for file in files)  # asking deletes nothing
    response = post(admin_browser, address, **form)

    assert (response.status_code, response.headers["location"]) == (303, "/admin/recovery")
    assert linked_media(admin_browser.get("/admin/recovery").text) == [kept]
    for file in files[:8]:
        wait_until_removed(file)
    assert files[8].exists()
    assert post(admin_browser, address, **form).status_code == 404
    assert admin_browser.get(address).status_code == 404


def test_deletes_one_file_for_good_after_asking(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    first, second = upload_to_trip(admin_browser, app_user, "red"), upload_to_trip(admin_browser, app_user, "green")
    delete(admin_browser, app_user, [first, second])
    files = [stored_file(admin_browser, media_id) for media_id in (first, second)]
    address = f"/admin/recovery/media/{first}/delete"
    assert f'href="{address}"' in admin_browser.get("/admin/recovery").text
    assert f'href="{address}"' in media_page(admin_browser, first)

    page, form = question(admin_browser, address)
    assert "Delete red.jpg permanently?" in page
    assert thumbnails(page) == [first]
    response = post(admin_browser, address, **form)

    assert (response.status_code, response.headers["location"]) == (303, "/admin/recovery")
    assert linked_media(admin_browser.get("/admin/recovery").text) == [second]
    wait_until_removed(files[0])
    assert files[1].exists()
    assert post(admin_browser, address, **form).status_code == 404
    assert "6 days left" in media_page(admin_browser, second)


def test_deleting_for_good_needs_the_form_of_a_logged_in_admin(
    admin_browser: TestClient, app_user: dict[str, str]
) -> None:
    deleted = upload_to_trip(admin_browser, app_user, "red")
    delete(admin_browser, app_user, [deleted])
    (deletion_id,) = deletion_ids(admin_browser.get("/admin/recovery").text)
    addresses = [f"/admin/recovery/{deletion_id}/delete", f"/admin/recovery/media/{deleted}/delete"]
    _page, form = question(admin_browser, addresses[0])

    for address in addresses:
        assert admin_browser.post(address, data=form).status_code == 403  # no token of the form's

    admin_browser.cookies.clear()
    for address in addresses:
        assert admin_browser.post(address, data=form, headers=app_user, follow_redirects=False).status_code == 303
        assert admin_browser.get(address, headers=app_user, follow_redirects=False).status_code == 303

    assert admin_browser.app.state.deletions.expired_deletion_ids() == []


def test_undoing_twice_says_it_is_gone(admin_browser: TestClient, app_user: dict[str, str]) -> None:
    delete(admin_browser, app_user, [upload_to_trip(admin_browser, app_user, "red")])
    (deletion_id,) = deletion_ids(admin_browser.get("/admin/recovery").text)
    post(admin_browser, f"/admin/recovery/{deletion_id}/undo")

    response = post(admin_browser, f"/admin/recovery/{deletion_id}/undo")

    assert response.status_code == 404
    assert "undone already" in response.text
    assert admin_browser.get(f"/admin/recovery/{deletion_id}/undo").status_code == 404


@pytest.mark.parametrize(
    "after, text",
    [
        (timedelta(0), "7 days left"),
        (timedelta(days=5, hours=1), "1 day left"),
        (timedelta(days=6, hours=4, minutes=30), "19 hours left"),
        (timedelta(days=6, hours=23), "1 hour left"),
        (timedelta(days=6, hours=23, minutes=30), "less than an hour left"),
        (timedelta(days=7, seconds=1), "less than an hour left"),  # it ended while the page was made
    ],
)
def test_says_how_much_time_is_left(after: timedelta, text: str) -> None:
    expires_at = DELETED_AT + timedelta(days=7)
    deletion = DeletionInfo(id=1, username="app_user", created_at=DELETED_AT, expires_at=expires_at, items=[])

    assert time_left(deletion, deletion.created_at + after) == text


@pytest.mark.parametrize("ended_by_admin", [True, False])
def test_what_is_over_is_gone_before_the_cleanup(
    admin_browser: TestClient, app_user: dict[str, str], ended_by_admin: bool
) -> None:
    first, second = upload_to_trip(admin_browser, app_user, "red"), upload_to_trip(admin_browser, app_user, "green")
    file = stored_file(admin_browser, first)
    delete(admin_browser, app_user, [first, second])
    deletions = admin_browser.app.state.deletions
    (deletion,) = deletions.list_deletions()
    created_at = deletion.created_at
    if ended_by_admin:
        deletions.end_deletion(deletion.id, created_at)  # without the page, which starts the cleanup
    else:
        created_at -= timedelta(days=7)
        with admin_browser.app.state.database.session() as session:
            session.execute(update(Deletion).where(Deletion.id == deletion.id).values(created_at=created_at))
            session.commit()

    assert "Nothing is deleted." in admin_browser.get("/admin/recovery").text
    assert file.exists()
    for path in ("", "/file", "/thumbnail"):
        assert admin_browser.get(f"/admin/recovery/media/{first}{path}").status_code == 404

    assert admin_browser.get(f"/admin/recovery/{deletion.id}/undo").status_code == 404
    for address in (f"/admin/recovery/{deletion.id}/delete", f"/admin/recovery/media/{first}/delete"):
        assert admin_browser.get(address).status_code == 404
        assert post(admin_browser, address, created_at=created_at.isoformat()).status_code == 404

    assert post(admin_browser, f"/admin/recovery/{deletion.id}/undo").status_code == 404
    assert post(admin_browser, f"/admin/recovery/media/{first}/undo").status_code == 404
