# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Settings → Server: Server Management through the host helper, whose shared folder is a temporary one here."""

import json
import os
import re
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from photobook_db.admin_web.settings import SECTIONS, _rough_duration
from photobook_db.app import create_app
from photobook_db.config import Config
from photobook_db.services.auth import Role
from photobook_db.services.server_management import ServerManagement

from ..helpers import PASSWORD
from .conftest import post
from .test_settings import search_index
from .test_updates import github_says

SERVER = "/admin/settings?section=server"
UPDATES = "/admin/settings?section=updates"
LIBRARY = "/home/kid/Pictures/photobook-library"


def helper_status(**changes: Any) -> dict[str, Any]:
    """An idle helper after its first port change, as deploy/host/manage.sh writes it."""
    return {
        "helper_version": 1,
        "state": "idle",
        "unit": {
            "port": 8737,
            "address": "127.0.0.1",
            "image": "ghcr.io/oesusdevelopmentstudios/photobook-db:latest",
            "library_dir": LIBRARY,
            "data_dir": f"{LIBRARY}/.photobook",
        },
        "request": {"id": "4f1c", "kind": "port", "value": "8737"},
        "phase": None,
        "progress": None,
        "outcome": "done",
        "message": "The server now listens on port 8737.",
        "finished_at": "2026-12-05T10:15:00Z",
        "log": ["2026-12-05T10:14:58Z changing the port from 9000 to 8737", "2026-12-05T10:15:00Z done: <ok>"],
    } | changes


@pytest.fixture
def shared(admin_browser: TestClient, tmp_path: Path) -> Path:
    """The folder shared with the host helper, as /manage is in the container."""
    folder = tmp_path / "manage"
    folder.mkdir()
    library = tmp_path / "measured-library"  # what a move would take; the app's own library is elsewhere
    library.mkdir()
    with (library / "clip.mp4").open("wb") as clip:
        clip.truncate(6_000_000_000)  # sparse; 2 minutes at 50 MB/s, with the restart 2 minutes 30 seconds
    admin_browser.app.state.server_management = ServerManagement(folder, library, tmp_path / "data")
    return folder


def helper_says(shared: Path, **changes: Any) -> None:
    (shared / "status.json").write_text(json.dumps(helper_status(**changes)))


def folders_on(page: str) -> dict[str, str]:
    """The folders a page names, as the admin reads them."""
    found = re.findall(r"<dt>(Library folder|Database folder)</dt>\s*<dd>(.*?)</dd>", page, re.DOTALL)
    return {name: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", folder)).strip() for name, folder in found}


def send(browser: TestClient, form: str, url: str = "http://testserver", **fields: str) -> Response:
    return post(browser, f"{url}/admin/settings/server/{form}", **fields)


def request_lines(shared: Path) -> list[str]:
    return [line for line in (shared / "request").read_text().splitlines() if not line.startswith("id=")]


def text_of(page: str) -> str:
    content = page.split('<div class="settings-content">')[1]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", content)).strip()


def field_value(page: str, form: str, name: str) -> str:
    form_html = page.split(f'action="/admin/settings/server/{form}"')[1].split("</form>")[0]
    found = re.search(rf'name="{name}"[^>]*value="([^"]*)"', form_html)
    assert found is not None
    return found.group(1)


def test_the_pages_show_the_folders_as_they_are_on_the_host(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)
    library = {"Library folder": LIBRARY}

    assert folders_on(admin_browser.get("/admin").text) == library | {"Database folder": f"{LIBRARY}/.photobook"}
    assert folders_on(admin_browser.get("/admin/settings?section=library").text) == library


def test_the_overview_names_a_podman_volume(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared, unit=helper_status()["unit"] | {"data_dir": "photobook-data"})

    assert folders_on(admin_browser.get("/admin").text)["Database folder"] == "Podman volume photobook-data"


def test_the_overview_shows_the_folders_the_environment_names(config: Config) -> None:
    named = replace(config, host_library_dir=Path("/srv/photos"), host_data_dir=Path("/srv/photos-data"))
    with TestClient(create_app(named)) as browser:
        browser.app.state.auth.create_user("admin_user", PASSWORD, Role.ADMIN)
        page = browser.post("/admin/login", data={"username": "admin_user", "password": PASSWORD}).text

    assert folders_on(page) == {"Library folder": "/srv/photos", "Database folder": "/srv/photos-data"}


def test_a_folder_only_known_inside_the_container_says_so(admin_browser: TestClient, shared: Path) -> None:
    folders = folders_on(admin_browser.get("/admin").text)  # no helper, nothing in the environment

    assert folders["Database folder"].endswith("/data · only in the container, lost with it")


def test_a_server_outside_the_container_has_no_server_management(admin_browser: TestClient) -> None:
    page = admin_browser.get(SERVER).text

    assert "Server Management is unavailable" in text_of(page)
    assert "sh -s -- --replace" not in page  # nothing to add here
    assert "/admin/settings/server/" not in page


def test_without_the_helper_says_how_to_add_it(admin_browser: TestClient, shared: Path) -> None:
    page = admin_browser.get(SERVER).text

    assert "Server management component is missing." in text_of(page)
    assert "install.sh | sh -s -- --replace" in page
    assert "/admin/settings/server/" not in page


def test_a_helper_without_a_unit_says_so(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared, unit=None)

    page = admin_browser.get(SERVER).text

    assert "Server management component is missing." in text_of(page)  # install.sh sets the unit up too
    assert "install.sh | sh -s -- --replace" in page
    assert "/admin/settings/server/" not in page


def test_shows_what_the_helper_reports(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)

    page = admin_browser.get(SERVER).text

    assert field_value(page, "port", "port") == "8737"
    assert field_value(page, "library", "folder") == LIBRARY
    assert field_value(page, "database", "folder") == f"{LIBRARY}/.photobook"
    text = text_of(page)
    assert "Only this computer can connect (127.0.0.1)." in text
    assert "The database inside it moves along." in text
    assert "Image ghcr.io/oesusdevelopmentstudios/photobook-db:latest" in text
    assert "Last change The server now listens on port 8737. · 2026-12-05 10:15 UTC" in text
    assert "done: &lt;ok&gt;" in page  # the log, escaped
    assert " disabled" not in page


def test_a_server_for_other_devices_and_a_database_in_a_volume(admin_browser: TestClient, shared: Path) -> None:
    status = helper_status()
    status["unit"] |= {"address": "", "data_dir": "photobook-data"}
    (shared / "status.json").write_text(json.dumps(status))

    page = admin_browser.get(SERVER).text

    text = text_of(page)
    assert "Other devices in the network can connect." in text
    assert "The database inside it moves along." not in text
    assert "Database folder The Podman volume photobook-data" in text
    assert 'action="/admin/settings/server/database"' not in page


def test_changes_the_port(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)

    response = send(admin_browser, "port", url="http://testserver:8737", port="9000", password=PASSWORD)

    assert response.status_code == 200  # the page itself: the server may be gone before a redirect is followed
    assert request_lines(shared) == ["kind=port", "value=9000"]
    text = text_of(response.text)
    assert "The server restarts on port 9000 in a few seconds: continue at" in text
    assert '<a href="http://testserver:9000/admin/settings?section=server">' in response.text
    assert "The apps connect to the new port from now on" in text


def test_a_port_change_through_a_proxy_has_no_new_address_to_offer(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)

    response = send(admin_browser, "port", url="http://testserver:8080", port="9000", password=PASSWORD)  # a proxy

    assert "a reverse proxy in front of it needs the new port too" in text_of(response.text)
    assert "continue at" not in response.text


@pytest.mark.parametrize(
    ("form", "kind", "noun", "back_in"),
    [("library", "library_dir", "library", "3 minutes"), ("database", "data_dir", "database", "1 minute")],
)
def test_moves_a_folder(admin_browser: TestClient, shared: Path, form: str, kind: str, noun: str, back_in: str) -> None:
    helper_says(shared)

    response = send(admin_browser, form, folder=" /home/kid/Photos ", password=PASSWORD)

    assert response.status_code == 200
    assert request_lines(shared) == [f"kind={kind}", "value=/home/kid/Photos"]
    assert (
        f"The server stops while the {noun} moves to /home/kid/Photos . "
        f"The server should come back online in around {back_in}. "
        "Please do not restart the host machine during this time."
    ) in text_of(response.text)
    assert "<code>/home/kid/Photos</code>" in response.text  # without the spaces typed around it


@pytest.mark.parametrize(
    ("minutes", "shown"),
    [(0, "1 minute"), (1.02, "2 minutes"), (59, "59 minutes"), (60, "1 hour"), (61, "1 hour 5 minutes"),
     (120, "2 hours"), (122, "2 hours 5 minutes")],
)
def test_rounds_the_time_a_move_takes_up(minutes: float, shown: str) -> None:
    assert _rough_duration(timedelta(minutes=minutes)) == shown


def test_needs_the_password_again(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)

    response = send(admin_browser, "port", port="9000", password="not the password")

    assert response.status_code == 403
    assert "Wrong password." in response.text
    assert field_value(response.text, "port", "port") == "9000"  # kept for another try
    assert not (shared / "request").exists()


# Measuring a folder walks all of it: not for a request that is refused anyway
def test_a_wrong_password_measures_no_folder(
    admin_browser: TestClient, shared: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper_says(shared)
    measured: list[object] = []
    monkeypatch.setattr(admin_browser.app.state.server_management, "move_estimate", measured.append)

    response = send(admin_browser, "library", folder="/srv/photos", password="not the password")

    assert response.status_code == 403
    assert measured == []


@pytest.mark.parametrize(
    ("form", "fields", "message"),
    [
        pytest.param("port", {"port": "80"}, "Port: A port from 1024 to 65535.", id="port"),
        pytest.param("library", {"folder": "Photos"}, "Folder: A full path from /", id="folder"),
    ],
)
def test_a_refused_value_stays_in_its_form(
    admin_browser: TestClient, shared: Path, form: str, fields: dict[str, str], message: str
) -> None:
    helper_says(shared)

    response = send(admin_browser, form, password=PASSWORD, **fields)

    assert response.status_code == 422
    assert message in response.text
    assert field_value(response.text, form, next(iter(fields))) == next(iter(fields.values()))
    assert not (shared / "request").exists()


def test_waits_while_the_helper_works(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared, state="working", phase="copying", progress={"done": 250, "total": 1000}, outcome=None)

    page = admin_browser.get(SERVER).text

    assert "The host helper is working on a change (copying, 25%)." in text_of(page)
    assert page.count("<fieldset disabled>") == 3
    response = send(admin_browser, "port", port="9000", password=PASSWORD)
    assert response.status_code == 409
    assert "Server Management is busy." in response.text
    assert not (shared / "request").exists()


def test_says_when_the_helper_has_not_taken_a_request(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)
    send(admin_browser, "port", port="9000", password=PASSWORD)
    assert "The host helper is working on a change." in text_of(admin_browser.get(SERVER).text)
    eleven_minutes_ago = time.time() - 11 * 60
    os.utime(shared / "request", (eleven_minutes_ago, eleven_minutes_ago))

    page = admin_browser.get(SERVER).text

    assert "without being taken. Is the helper running?" in text_of(page)
    assert "systemctl --user status photobook-db-manage.path" in page
    assert "<fieldset disabled>" not in page  # a new request may replace it


def test_every_setting_can_be_searched_for_with_a_helper(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)

    page = admin_browser.get(SERVER).text

    on_the_page = re.findall(r'class="(?:[\w-]+ )?setting" id="([\w-]+)"', page)
    assert on_the_page == ["server-port", "server-library-folder", "server-database-folder", "server-last-change"]
    assert on_the_page == [setting_id for key, setting_id, _keywords, _label in search_index(page) if key == "server"]


def test_the_library_section_leads_to_server_management(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)

    page = admin_browser.get("/admin/settings?section=library").text

    assert 'Can be moved under <a href="/admin/settings?section=server">Server</a>.' in page
    assert "PHOTOBOOK_LIBRARY_DIR</code> when" not in page


def test_without_server_management_the_library_section_says_how_to_set_the_folder(admin_browser: TestClient) -> None:
    page = admin_browser.get("/admin/settings?section=library").text

    assert "Set with <code>PHOTOBOOK_LIBRARY_DIR</code> when the server starts." in page


# Settings → Updates: the Update button

def update(browser: TestClient, **fields: str) -> Response:
    return post(browser, "/admin/settings/updates/update", **fields)


def test_no_update_without_a_newer_release(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)
    github_says(admin_browser, "v0.3.1")

    page = admin_browser.get(UPDATES).text

    assert 'id="update-server"' not in page
    response = update(admin_browser, password=PASSWORD)
    assert response.status_code == 409
    assert "No newer release." in response.text
    assert not (shared / "request").exists()


def test_updates_to_the_newer_release(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)
    github_says(admin_browser, "v0.3.2")

    page = admin_browser.get(UPDATES).text
    assert "Update to 0.3.2" in page
    assert 'name="new_line_confirmed"' not in page  # the same line
    response = update(admin_browser, password=PASSWORD, version="9.9.9")  # a version the form names is not used

    assert response.status_code == 200
    assert request_lines(shared) == ["kind=update", "value=0.3.2"]
    text = text_of(response.text)
    assert "Sent to the host helper. It downloads photobook-db 0.3.2 while the server runs" in text
    assert "The server should come back online in a few minutes. Please do not restart the host machine" in text


def test_needs_the_password_again_to_update(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)
    github_says(admin_browser, "v0.3.1")

    response = update(admin_browser, password="not the password")

    assert response.status_code == 403
    assert not (shared / "request").exists()


def test_a_new_line_is_confirmed_a_second_time(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)
    github_says(admin_browser, "v0.4.0")

    page = admin_browser.get(UPDATES).text
    assert re.search(r'<input type="checkbox" name="new_line_confirmed" value="true" required>', page)
    assert "0.4.0 starts a new 0.x line: the apps of this line cannot connect to it until they are updated too." in (
        text_of(page)
    )
    unconfirmed = update(admin_browser, password=PASSWORD)  # a browser checks the box too; this one did not

    assert unconfirmed.status_code == 422
    assert "Confirmation: Tick that the apps need their new version too." in unconfirmed.text
    assert not (shared / "request").exists()
    assert update(admin_browser, password=PASSWORD, new_line_confirmed="true").status_code == 200
    assert request_lines(shared) == ["kind=update", "value=0.4.0"]


def test_updates_to_a_release_found_while_the_daily_check_is_off(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared)
    github_says(admin_browser, "v0.3.2")
    admin_browser.app.state.updates.set_enabled(False)

    assert "Update to 0.3.2" in admin_browser.get(UPDATES).text
    assert update(admin_browser, password=PASSWORD).status_code == 200
    assert request_lines(shared) == ["kind=update", "value=0.3.2"]


def test_the_update_waits_while_the_helper_works(admin_browser: TestClient, shared: Path) -> None:
    helper_says(shared, state="working", outcome=None)
    github_says(admin_browser, "v0.3.2")

    page = admin_browser.get(UPDATES).text

    form = page.split('action="/admin/settings/updates/update"')[1].split("</form>")[0]
    assert "<fieldset disabled>" in form


def test_without_server_management_says_how_to_update(admin_browser: TestClient) -> None:
    github_says(admin_browser, "v0.3.2")

    page = admin_browser.get(UPDATES).text

    assert 'action="/admin/settings/updates/update"' not in page
    assert "Update it the way it was installed" in text_of(page)
    assert update(admin_browser, password=PASSWORD).status_code == 409  # server_management_unavailable


@pytest.mark.parametrize("newer", [False, True])
def test_the_update_can_be_searched_for_while_there_is_one(
    admin_browser: TestClient, shared: Path, newer: bool
) -> None:
    helper_says(shared)
    github_says(admin_browser, "v0.3.2" if newer else "v0.3.1")

    page = admin_browser.get(UPDATES).text

    on_the_page = re.findall(r'class="(?:[\w-]+ )?setting" id="([\w-]+)"', page)
    assert on_the_page == [setting_id for key, setting_id, _keywords, _label in search_index(page) if key == "updates"]
    assert ("update-server" in on_the_page) == newer
    # The search lists the results under their sections in the index's order: as in the sidebar, each section once
    sections = [key for key, _setting_id, _keywords, _label in search_index(page)]
    shown = [key for key in SECTIONS if key != "tagging"]  # the standard edition has no tagging
    assert sorted(set(sections), key=sections.index) == shown
    assert sections == sorted(sections, key=shown.index)
