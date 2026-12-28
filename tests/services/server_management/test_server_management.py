# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""ServerManagement against a temporary shared folder, with status.json written as the host helper writes it."""

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from photobook_db.services.server_management import (
    MOVE_RESTART_TIME,
    HelperRequest,
    HostFolder,
    Progress,
    RequestKind,
    ServerManagement,
    UnitValues,
)
from photobook_db.services.updates import AvailableUpdate
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

LIBRARY = "/home/kid/Pictures/photobook-library"
RELEASES = "https://github.com/example/releases/tag/"


def helper_status(**changes: Any) -> dict[str, Any]:
    """An idle helper after a port change, as deploy/host/manage.sh writes it."""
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
        "log": ["2026-12-05T10:14:58Z changing the port from 9000 to 8737", "2026-12-05T10:15:00Z done: …"],
    } | changes


def managing(shared: Path | None) -> ServerManagement:
    """Its library and database folders matter only to the move estimate, which has tests of its own."""
    return ServerManagement(shared, Path("/nowhere/library"), Path("/nowhere/data"))


@pytest.fixture
def shared(tmp_path: Path) -> Path:
    folder = tmp_path / "manage"
    folder.mkdir()
    return folder


def write_status(shared: Path, status: dict[str, Any] | str) -> None:
    (shared / "status.json").write_text(status if isinstance(status, str) else json.dumps(status))


def request_lines(shared: Path) -> list[str]:
    return (shared / "request").read_text().splitlines()


def test_without_a_shared_folder_there_is_nothing_to_manage() -> None:
    management = managing(None)

    state = management.current()

    assert not state.configured
    assert not state.available
    with pytest.raises(Problem) as refused:
        management.request_port(9000)
    assert refused.value.code == "server_management_unavailable"


def test_without_a_status_there_is_no_helper(shared: Path) -> None:
    management = managing(shared)

    state = management.current()

    assert state.configured
    assert state.status is None
    assert not state.available
    with pytest.raises(Problem) as refused:
        management.request_folder(RequestKind.LIBRARY_DIR, "/home/kid/Photos")
    assert refused.value.code == "server_management_unavailable"
    assert not (shared / "request").exists()


def test_reads_the_helpers_status(shared: Path) -> None:
    write_status(shared, helper_status())

    state = managing(shared).current()

    assert state.available
    assert not state.busy
    status = state.status
    assert status is not None
    assert status.helper_version == 1
    assert not status.working
    assert status.unit == UnitValues(
        port=8737,
        address="127.0.0.1",
        image="ghcr.io/oesusdevelopmentstudios/photobook-db:latest",
        library_dir=LIBRARY,
        data_dir=f"{LIBRARY}/.photobook",
    )
    assert status.request == HelperRequest(id="4f1c", kind="port", value="8737")
    assert status.outcome == "done"
    assert status.message == "The server now listens on port 8737."
    assert status.finished_at == datetime(2026, 12, 5, 10, 15)  # UTC, naive
    assert status.log[0].endswith("changing the port from 9000 to 8737")


def test_reads_a_move_in_progress(shared: Path) -> None:
    write_status(shared, helper_status(
        state="working", request={"id": None, "kind": "library_dir", "value": "/mnt/photos"}, phase="copying",
        progress={"done": 1500, "total": 6000}, outcome=None, message=None, finished_at=None,
    ))

    state = managing(shared).current()

    assert state.busy
    assert state.status is not None
    assert state.status.working
    assert state.status.request == HelperRequest(id=None, kind="library_dir", value="/mnt/photos")
    assert state.status.phase == "copying"
    assert state.status.progress == Progress(done=1500, total=6000)
    assert state.status.finished_at is None


def test_reads_a_status_without_a_unit(shared: Path) -> None:
    write_status(shared, helper_status(unit=None, request=None, outcome=None, message=None, finished_at=None, log=[]))

    status = managing(shared).current().status

    assert status is not None
    assert status.unit is None
    assert status.request is None
    assert status.log == ()


@pytest.mark.parametrize(
    "status",
    [
        pytest.param("not JSON", id="not_json"),
        pytest.param("[]", id="not_an_object"),
        pytest.param(json.dumps(helper_status(helper_version=None)), id="no_version"),
        pytest.param(json.dumps(helper_status(helper_version="1")), id="version_as_text"),
        pytest.param(json.dumps(helper_status(unit="8737")), id="unit_not_an_object"),
        pytest.param(json.dumps(helper_status(finished_at="yesterday")), id="no_time"),
    ],
)
def test_an_unreadable_status_counts_as_no_helper(shared: Path, status: str) -> None:
    write_status(shared, status)

    state = managing(shared).current()

    assert state.status is None
    assert not state.available


def test_a_helper_older_than_needed_is_not_available(shared: Path) -> None:
    write_status(shared, helper_status(helper_version=0))

    assert not managing(shared).current().available


def test_requests_a_port(shared: Path) -> None:
    write_status(shared, helper_status())
    management = managing(shared)

    request_id = management.request_port(9000)

    assert request_lines(shared) == [f"id={request_id}", "kind=port", "value=9000"]
    assert sorted(path.name for path in shared.iterdir()) == ["request", "status.json"]  # nothing half written
    state = management.current()
    assert state.waiting is not None
    assert state.waiting.id == request_id
    assert state.waiting.kind == "port"
    assert state.waiting.value == "9000"
    assert abs(state.waiting.written_at - utc_now()) < timedelta(seconds=5)
    assert not state.waiting.timed_out
    assert state.busy


@pytest.mark.parametrize(
    ("kind", "folder", "written"),
    [
        pytest.param(RequestKind.LIBRARY_DIR, "/home/kid/Photos", "/home/kid/Photos", id="library"),
        pytest.param(RequestKind.DATA_DIR, " /mnt/disk/photobook/ ", "/mnt/disk/photobook", id="database_tidied"),
    ],
)
def test_requests_a_folder(shared: Path, kind: RequestKind, folder: str, written: str) -> None:
    write_status(shared, helper_status())

    request_id = managing(shared).request_folder(kind, folder)

    assert request_lines(shared) == [f"id={request_id}", f"kind={kind}", f"value={written}"]


def test_one_request_at_a_time(shared: Path) -> None:
    write_status(shared, helper_status())
    management = managing(shared)
    management.request_port(9000)

    with pytest.raises(Problem) as refused:
        management.request_port(9001)

    assert refused.value.code == "server_management_busy"
    assert "value=9000" in request_lines(shared)


def test_not_while_the_helper_works(shared: Path) -> None:
    write_status(shared, helper_status(state="working", outcome=None))

    with pytest.raises(Problem) as refused:
        managing(shared).request_port(9000)

    assert refused.value.code == "server_management_busy"
    assert not (shared / "request").exists()


def test_a_request_not_taken_in_ten_minutes_counts_as_failed(shared: Path) -> None:
    write_status(shared, helper_status())
    management = managing(shared)
    management.request_port(9000)
    eleven_minutes_ago = time.time() - 11 * 60
    os.utime(shared / "request", (eleven_minutes_ago, eleven_minutes_ago))

    state = management.current()

    assert state.waiting is not None
    assert state.waiting.timed_out
    assert not state.busy
    request_id = management.request_port(9001)  # replaces it
    assert request_lines(shared) == [f"id={request_id}", "kind=port", "value=9001"]


@pytest.mark.parametrize(
    ("port", "message"),
    [
        pytest.param(80, "A port from 1024 to 65535", id="below_1024"),
        pytest.param(65536, "A port from 1024 to 65535", id="above_65535"),
        pytest.param(8737, "The server uses port 8737 already", id="the_same"),
    ],
)
def test_refuses_a_port(shared: Path, port: int, message: str) -> None:
    write_status(shared, helper_status())

    with pytest.raises(Problem) as refused:
        managing(shared).request_port(port)

    assert refused.value.code == "validation_error"
    assert refused.value.extra["errors"] == [{"field": "port", "message": message}]
    assert not (shared / "request").exists()


@pytest.mark.parametrize(
    ("kind", "folder", "message"),
    [
        pytest.param(RequestKind.LIBRARY_DIR, "Pictures/photos", "A full path from /", id="relative"),
        pytest.param(RequestKind.LIBRARY_DIR, "", "A full path from /", id="empty"),
        *(pytest.param(RequestKind.LIBRARY_DIR, f"/home/kid/{name}", "cannot contain spaces",
                       id=f"forbidden-{index}")
          for index, name in enumerate(["my photos", "a:b", "100%", "it's", 'say"', "a\\b", "$HOME", "a`b",
                                        "line\nkind=port", "tab\there"])),
        pytest.param(RequestKind.LIBRARY_DIR, f"{LIBRARY}/", "It is there already", id="the_same_library"),
        pytest.param(RequestKind.DATA_DIR, f"{LIBRARY}/.photobook", "It is there already", id="the_same_database"),
    ],
)
def test_refuses_a_folder(shared: Path, kind: RequestKind, folder: str, message: str) -> None:
    write_status(shared, helper_status())

    with pytest.raises(Problem) as refused:
        managing(shared).request_folder(kind, folder)

    assert refused.value.code == "validation_error"
    assert message in refused.value.extra["errors"][0]["message"]
    assert not (shared / "request").exists()


def test_refuses_to_move_a_database_in_a_podman_volume(shared: Path) -> None:
    status = helper_status()
    status["unit"]["data_dir"] = "photobook-data"
    write_status(shared, status)

    with pytest.raises(Problem) as refused:
        managing(shared).request_folder(RequestKind.DATA_DIR, "/home/kid/database")

    assert "Podman volume photobook-data" in refused.value.extra["errors"][0]["message"]


def test_estimates_how_long_a_move_takes(tmp_path: Path) -> None:
    library = tmp_path / "library"
    (library / "trip").mkdir(parents=True)
    (library / "trip" / "clip.mp4").write_bytes(b"")
    with (library / "trip" / "clip.mp4").open("r+b") as clip:
        clip.truncate(4_000_000_000)  # sparse: counted as it is, 4 GB
    data = library / ".photobook"  # inside the library, as install.sh sets it up
    data.mkdir()
    (data / "photobook.sqlite3").write_bytes(b"x" * 1_000_000)
    (library / "elsewhere").symlink_to("/usr")  # a link is not followed
    management = ServerManagement(None, library, data)

    # At 50 MB/s, with 30 seconds to stop and start
    assert management.move_estimate(RequestKind.LIBRARY_DIR) == MOVE_RESTART_TIME + timedelta(seconds=80.02)
    assert management.move_estimate(RequestKind.DATA_DIR) == MOVE_RESTART_TIME + timedelta(seconds=0.02)


def update_to(version: str, same_line: bool = True) -> AvailableUpdate:
    return AvailableUpdate(version, same_line, RELEASES + version)


def test_requests_an_update(shared: Path) -> None:
    write_status(shared, helper_status())

    request_id = managing(shared).request_update(update_to("0.3.1"))

    assert request_lines(shared) == [f"id={request_id}", "kind=update", "value=0.3.1"]


def test_no_update_without_a_newer_release(shared: Path) -> None:
    write_status(shared, helper_status())

    with pytest.raises(Problem) as refused:
        managing(shared).request_update(None)

    assert (refused.value.status, refused.value.code) == (409, "no_update_available")
    assert not (shared / "request").exists()


def test_a_new_line_needs_a_confirmation(shared: Path) -> None:
    write_status(shared, helper_status())

    with pytest.raises(Problem) as refused:
        managing(shared).request_update(update_to("0.4.0", same_line=False))

    assert refused.value.extra["errors"] == [
        {"field": "confirmation", "message": "Tick that the apps need their new version too"}
    ]
    assert not (shared / "request").exists()
    request_id = managing(shared).request_update(update_to("0.4.0", same_line=False), new_line_confirmed=True)
    assert request_lines(shared) == [f"id={request_id}", "kind=update", "value=0.4.0"]


@pytest.mark.parametrize("version", ["v0.3.1", "0.3", "latest", "0.3.1;reboot", "0.3.1\nkind=port", ""])
def test_refuses_an_update_to_something_not_a_release(shared: Path, version: str) -> None:
    write_status(shared, helper_status())

    with pytest.raises(Problem) as refused:
        managing(shared).request_update(update_to(version))

    assert refused.value.extra["errors"] == [{"field": "version", "message": "A release such as 0.3.1"}]
    assert not (shared / "request").exists()


def test_an_update_waits_like_any_change(shared: Path) -> None:
    write_status(shared, helper_status(state="working", outcome=None))

    with pytest.raises(Problem) as refused:
        managing(shared).request_update(update_to("0.3.1"))

    assert refused.value.code == "server_management_busy"


INSIDE = (Path("/library"), Path("/data"))
NAMED = (Path("/srv/photos"), Path("/srv/photos-data"))  # by the environment


def test_the_folders_are_the_hosts_as_the_helper_reports_them(shared: Path) -> None:
    (shared / "status.json").write_text(json.dumps(helper_status()))

    folders = ServerManagement(shared, *INSIDE, host_folders=NAMED).host_folders()

    assert (folders.library, folders.data) == (HostFolder(LIBRARY), HostFolder(f"{LIBRARY}/.photobook"))


def test_the_folders_follow_a_move(shared: Path) -> None:
    management = ServerManagement(shared, *INSIDE, host_folders=NAMED)
    moved = helper_status()["unit"] | {"library_dir": "/mnt/photos", "data_dir": "/mnt/photos/.photobook"}
    for unit in (helper_status()["unit"], moved):
        (shared / "status.json").write_text(json.dumps(helper_status(unit=unit)))
        assert management.host_folders().library.path == unit["library_dir"]
        assert management.host_folders().data.path == unit["data_dir"]


def test_a_database_in_a_podman_volume_is_no_folder(shared: Path) -> None:
    unit = helper_status()["unit"] | {"data_dir": "photobook-data"}
    (shared / "status.json").write_text(json.dumps(helper_status(unit=unit)))

    assert ServerManagement(shared, *INSIDE).host_folders().data == HostFolder("photobook-data", is_volume=True)


def test_without_a_helper_the_folders_come_from_the_environment(shared: Path) -> None:
    folders = ServerManagement(shared, *INSIDE, host_folders=NAMED).host_folders()

    assert (folders.library, folders.data) == (HostFolder("/srv/photos"), HostFolder("/srv/photos-data"))


# As a container has them: its own files, a folder of a drive the host has somewhere, a named volume
MOUNTS = r"""1871 1500 0:120 / / rw,relatime - overlay overlay rw
1405 1871 0:55 /Pictures/my\040library /library rw,relatime - btrfs /dev/mapper/disk rw,subvol=/
1406 1871 0:39 /home/kid/.local/share/containers/storage/volumes/photobook-data/_data /data rw - btrfs /dev/sda3 rw
"""


def test_else_the_container_says_what_it_knows(shared: Path) -> None:
    mounts_file = shared / "mountinfo"
    mounts_file.write_text(MOUNTS)

    folders = ServerManagement(shared, *INSIDE, mounts_file=mounts_file).host_folders()

    assert folders.library == HostFolder("/Pictures/my library", is_partial=True)
    assert folders.data == HostFolder("photobook-data", is_volume=True)


@pytest.mark.parametrize("mounts", [None, "", MOUNTS.splitlines()[0]], ids=["no list", "empty", "no mounts"])
def test_a_folder_that_is_no_mount_is_only_in_the_container(shared: Path, mounts: str | None) -> None:
    mounts_file = shared / "mountinfo"
    if mounts is not None:
        mounts_file.write_text(mounts)

    folders = ServerManagement(shared, *INSIDE, mounts_file=mounts_file).host_folders()

    assert folders.data == HostFolder("/data", in_container=True)


def test_measures_a_disk_once(tmp_path: Path) -> None:
    [(folder, space)] = ServerManagement(None, tmp_path, tmp_path).disk_space().items()

    assert folder == RequestKind.LIBRARY_DIR
    assert space is not None and 0 < space.free <= space.total


def test_a_folder_on_a_missing_drive_cannot_be_measured(tmp_path: Path) -> None:
    spaces = ServerManagement(None, tmp_path / "unplugged", tmp_path).disk_space()

    assert spaces[RequestKind.LIBRARY_DIR] is None
    assert spaces[RequestKind.DATA_DIR] is not None


def test_outside_a_container_the_servers_own_folders_are_the_hosts() -> None:
    folders = ServerManagement(None, Path("/home/kid/library"), Path("/home/kid/data")).host_folders()

    assert (folders.library, folders.data) == (HostFolder("/home/kid/library"), HostFolder("/home/kid/data"))
