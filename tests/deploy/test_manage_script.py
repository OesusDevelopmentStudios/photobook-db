# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""deploy/host/manage.sh, the host helper, run with sh against fake podman, systemctl, quadlet and ss (and cp, stat
and df where a test needs a failing copy, another disk or a full one) in a temporary home folder with a small library:
the requests it carries out, what it refuses, how it puts the old unit and folders back, and that nothing the
container writes into the shared folder makes it act outside it."""

import json
import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "host" / "manage.sh"
EXAMPLE_UNIT = Path(__file__).resolve().parents[2] / "deploy" / "photobook-db.container"

# The fake server is healthy unless its unit contains FAKE_SICK_TEXT; FAKE_HOLD_HEALTH makes the health check wait
# until a file <hold>.release exists.
FAKE_COMMANDS = {
    "podman": """
unit="$HOME/.config/containers/systemd/photobook-db.container"
if [ -n "${FAKE_HOLD_HEALTH:-}" ]; then
    touch "$FAKE_HOLD_HEALTH.waiting"
    until [ -e "$FAKE_HOLD_HEALTH.release" ]; do sleep 0.05; done
fi
if [ -n "${FAKE_SICK_TEXT:-}" ] && grep -qF "$FAKE_SICK_TEXT" "$unit"; then
    echo unhealthy
else
    echo healthy
fi
""",
    "systemctl": """
unit="$HOME/.config/containers/systemd/photobook-db.container"
case $* in
    *is-failed*) [ -n "${FAKE_SICK_TEXT:-}" ] && grep -qF "$FAKE_SICK_TEXT" "$unit" ;;
    *daemon-reload*) [ -z "${FAKE_RELOAD_FAILS:-}" ] ;;
    *restart*)
        echo "  with $(grep '^PublishPort=' "$unit")" >> "$FAKE_CALLS"
        echo "  library $(sed -n 's#^Volume=\\(.*\\):/library.*#\\1#p' "$unit")" >> "$FAKE_CALLS" ;;
esac
""",
    "quadlet": """
echo "  checking $(grep '^PublishPort=' "$QUADLET_UNIT_DIRS/photobook-db.container")" >> "$FAKE_CALLS"
if [ -n "${FAKE_QUADLET_REFUSES:-}" ]; then
    echo "unsupported key 'PublishPort'" >&2
    exit 1
fi
echo "---photobook-db.service---"
""",
    "ss": """
case " $* " in
    *":${FAKE_BUSY_PORT:-none} "*) echo "LISTEN 0 4096 0.0.0.0:$FAKE_BUSY_PORT 0.0.0.0:*" ;;
esac
""",
    # The copy of a move (cp -R): FAKE_COPY_FAILS stops it with an error, FAKE_COPY_CORRUPTS changes a copied photo,
    # FAKE_HOLD_COPY waits after copying a.jpg until a file <hold>.release exists.
    "cp": """
case " $* " in
    *" -R "*)
        for target; do source=${previous:-}; previous=$target; done
        if [ -n "${FAKE_HOLD_COPY:-}" ]; then
            /usr/bin/cp "$source/a.jpg" "$target/"
            touch "$FAKE_HOLD_COPY.waiting"
            until [ -e "$FAKE_HOLD_COPY.release" ]; do sleep 0.05; done
        fi
        /usr/bin/cp "$@" || exit
        if [ -n "${FAKE_COPY_FAILS:-}" ]; then
            echo "cp: error writing '$target/trip/b.jpg': No space left on device" >&2
            exit 1
        fi
        [ -z "${FAKE_COPY_CORRUPTS:-}" ] || printf x >> "$target/trip/b.jpg"
        exit 0 ;;
esac
exec /usr/bin/cp "$@"
""",
    # Paths under FAKE_OTHER_DISK are on another file system.
    "stat": """
for path; do :; done
case $path in
    "${FAKE_OTHER_DISK:-/nowhere}"*) echo "4242 /other-disk" ;;
    *) exec /usr/bin/stat "$@" ;;
esac
""",
    # FAKE_HOLD_CHECK: the sums of the folder FAKE_HOLD_CHECK_IN wait until a file <hold>.release exists.
    "sha256sum": """
if [ -n "${FAKE_HOLD_CHECK:-}" ] && [ "$PWD" = "$FAKE_HOLD_CHECK_IN" ]; then
    touch "$FAKE_HOLD_CHECK.waiting"
    until [ -e "$FAKE_HOLD_CHECK.release" ]; do sleep 0.05; done
fi
exec /usr/bin/sha256sum "$@"
""",
    "df": """
[ -n "${FAKE_FREE_KB:-}" ] || exec /usr/bin/df "$@"
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "fake 1000000 0 $FAKE_FREE_KB 0% /other-disk"
""",
}

UNIT_LINES = [
    "# Written by photobook-db's install.sh. Run it again to change the answers.",
    "[Container]",
    "Image=ghcr.io/oesusdevelopmentstudios/photobook-db:latest",
    "AutoUpdate=registry",
    "ContainerName=photobook-db",
    "PublishPort=127.0.0.1:8737:8737",
    "Volume={home}/Pictures/library:/library:Z",
    "Volume={home}/Pictures/library/.photobook:/data:Z",
    "Volume={home}/.local/share/photobook-db/manage:/manage:Z",
    "Volume=/etc/machine-id:/run/host/machine-id:ro",
    "Environment=PHOTOBOOK_HOST_LIBRARY_DIR={home}/Pictures/library",
    "[Install]",
    "WantedBy=default.target",
]


# As install.sh sets it up: the database and thumbnails in .photobook inside the library.
LIBRARY_FILES = {
    "a.jpg": b"\xff\xd8 a photo",
    "trip/b.jpg": b"\xff\xd8 another photo",
    ".photobook/photobook.sqlite3": b"SQLite format 3\x00",
    ".photobook/thumbnails/0a1b.webp": b"RIFF a thumbnail",
}


def files_in(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@dataclass
class Host:
    """This computer as the helper sees it: a home folder with the server's unit, and the commands it calls."""

    home: Path
    runtime_dir: Path
    environment: dict[str, str]
    calls_file: Path

    @property
    def unit_file(self) -> Path:
        return self.home / ".config" / "containers" / "systemd" / "photobook-db.container"

    @property
    def shared(self) -> Path:
        return self.home / ".local" / "share" / "photobook-db" / "manage"

    @property
    def library(self) -> Path:
        return self.home / "Pictures" / "library"

    @property
    def log_file(self) -> Path:
        return self.home / ".local" / "state" / "photobook-db" / "manage.log"

    def publish_line(self) -> str:
        return next(line for line in self.unit_file.read_text().splitlines() if line.startswith("PublishPort="))

    def request(self, text: str) -> None:
        """As the server writes it, into the shared folder."""
        self.shared.mkdir(parents=True, exist_ok=True)
        (self.shared / "request").write_text(text)

    def status(self) -> dict:
        return json.loads((self.shared / "status.json").read_text())

    def progress_done(self) -> int:
        """While a move runs; 0 before there is anything to show."""
        status_file = self.shared / "status.json"
        progress = json.loads(status_file.read_text()).get("progress") if status_file.exists() else None
        return progress["done"] if progress else 0

    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []

    def restarts(self) -> list[str]:
        """The PublishPort of each restart, in order."""
        calls = self.calls()
        return [calls[i + 1].strip() for i, call in enumerate(calls) if call.endswith(" restart photobook-db")]

    def restarted_libraries(self) -> list[str]:
        """The library folder of each restart, in order."""
        calls = self.calls()
        return [calls[i + 2].strip().removeprefix("library ")
                for i, call in enumerate(calls) if call.endswith(" restart photobook-db")]


@pytest.fixture
def host(tmp_path: Path) -> Host:
    home = tmp_path / "home"
    runtime_dir = tmp_path / "run"
    runtime_dir.mkdir()
    fakes = tmp_path / "bin"
    fakes.mkdir()
    calls_file = tmp_path / "calls"
    for name, body in FAKE_COMMANDS.items():
        fake = fakes / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "$FAKE_CALLS"\n{body}\n')
        fake.chmod(0o755)

    machine = Host(home, runtime_dir, {
        "PATH": f"{fakes}:/usr/bin:/bin",
        "HOME": str(home),
        "XDG_RUNTIME_DIR": str(runtime_dir),
        "FAKE_CALLS": str(calls_file),
        "LANG": "C.UTF-8",
    }, calls_file)
    machine.unit_file.parent.mkdir(parents=True)
    machine.unit_file.write_text("\n".join(UNIT_LINES).format(home=home) + "\n")
    for name, content in LIBRARY_FILES.items():
        (machine.library / name).parent.mkdir(parents=True, exist_ok=True)
        (machine.library / name).write_bytes(content)
    return machine


def wait_for(condition: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, f"never {what}"
        time.sleep(0.05)


def run_helper(host: Host) -> subprocess.CompletedProcess[str]:
    """As photobook-db-manage.service starts it."""
    return subprocess.run(
        ["sh", str(SCRIPT)], env=host.environment, capture_output=True, text=True, timeout=30
    )


def assert_left_nothing_behind(host: Host) -> None:
    assert sorted(path.name for path in host.shared.iterdir()) == ["status.json"]
    assert not any(host.runtime_dir.iterdir())


def test_without_a_request_it_only_writes_its_status(host: Host) -> None:
    unit_before = host.unit_file.read_text()

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    status = host.status()
    assert status["helper_version"] == 1
    assert status["state"] == "idle"
    assert status["unit"] == {
        "port": 8737,
        "address": "127.0.0.1",
        "image": "ghcr.io/oesusdevelopmentstudios/photobook-db:latest",
        "library_dir": f"{host.home}/Pictures/library",
        "data_dir": f"{host.home}/Pictures/library/.photobook",
    }
    assert status["request"] is None
    assert status["outcome"] is None
    assert host.calls() == []
    assert host.unit_file.read_text() == unit_before
    assert_left_nothing_behind(host)


def test_reads_the_example_unit(host: Host) -> None:
    host.unit_file.write_text(EXAMPLE_UNIT.read_text())

    run_helper(host)

    assert host.status()["unit"] == {
        "port": 8737,
        "address": "",  # every address: other devices too
        "image": "ghcr.io/oesusdevelopmentstudios/photobook-db:latest",
        "library_dir": f"{host.home}/Pictures/photobook-library",  # %h
        "data_dir": "photobook-data",  # a named volume
    }


def test_changes_the_port(host: Host) -> None:
    unit_before = host.unit_file.read_text()
    host.request("id=2f6c-41\nkind=port\nvalue=9000\n")

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    assert host.unit_file.read_text() == unit_before.replace(
        "PublishPort=127.0.0.1:8737:8737", "PublishPort=127.0.0.1:9000:8737"
    )
    calls = host.calls()
    assert "  checking PublishPort=127.0.0.1:9000:8737" in calls  # by Quadlet, before anything changed
    assert calls.index("systemctl --user daemon-reload") < calls.index("systemctl --user restart photobook-db")
    assert host.restarts() == ["with PublishPort=127.0.0.1:9000:8737"]
    status = host.status()
    assert status["state"] == "idle"
    assert status["request"] == {"id": "2f6c-41", "kind": "port", "value": "9000"}
    assert status["outcome"] == "done"
    assert status["message"] == "The server now listens on port 9000."
    assert status["finished_at"].endswith("Z")
    assert status["unit"]["port"] == 9000
    assert any("changing the port from 8737 to 9000" in line for line in status["log"])
    assert_left_nothing_behind(host)


def test_keeps_a_unit_open_to_other_devices_open(host: Host) -> None:
    host.unit_file.write_text(host.unit_file.read_text().replace("PublishPort=127.0.0.1:", "PublishPort="))
    host.request("kind=port\nvalue=9000\n")

    run_helper(host)

    assert host.publish_line() == "PublishPort=9000:8737"
    assert host.status()["unit"]["address"] == ""
    assert host.status()["request"]["id"] is None


@pytest.mark.parametrize(
    ("request_text", "environment", "message"),
    [
        pytest.param("kind=port\nvalue=http\n", {}, "http is not a port number.", id="not_a_number"),
        pytest.param("kind=port\nvalue=08080\n", {}, "08080 is not a port number.", id="leading_zero"),
        pytest.param("kind=port\n", {}, " is not a port number.", id="no_value"),
        pytest.param("kind=port\nvalue=80\n", {}, "between 1024 and 65535", id="below_1024"),
        pytest.param("kind=port\nvalue=70000\n", {}, "between 1024 and 65535", id="above_65535"),
        pytest.param("kind=port\nvalue=8737\n", {}, "uses port 8737 already", id="the_same_port"),
        pytest.param("kind=port\nvalue=9000\n", {"FAKE_BUSY_PORT": "9000"}, "Port 9000 is in use", id="port_in_use"),
        pytest.param("kind=port\nvalue=9000\n", {"FAKE_QUADLET_REFUSES": "1"}, "Quadlet does not accept",
                     id="quadlet_refuses"),
        pytest.param("kind=shell\nvalue=rm -rf ~\n", {}, 'does not know the request "shell"', id="unknown_kind"),
        pytest.param("value=9000\n", {}, 'does not know the request "none"', id="no_kind"),
    ],
)
def test_refuses_and_changes_nothing(host: Host, request_text: str, environment: dict[str, str], message: str) -> None:
    unit_before = host.unit_file.read_text()
    host.environment |= environment
    host.request(request_text)

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    status = host.status()
    assert status["outcome"] == "refused"
    assert message in status["message"]
    assert host.unit_file.read_text() == unit_before
    assert not any("systemctl" in call for call in host.calls())
    assert_left_nothing_behind(host)


def test_refuses_a_unit_with_two_ports(host: Host) -> None:
    host.unit_file.write_text(host.unit_file.read_text() + "[Container]\nPublishPort=8443:8443\n")
    host.request("kind=port\nvalue=9000\n")

    run_helper(host)

    assert "change it by hand" in host.status()["message"]
    assert host.restarts() == []


def test_refuses_without_a_unit(host: Host) -> None:
    host.unit_file.unlink()
    host.request("kind=port\nvalue=9000\n")

    run_helper(host)

    status = host.status()
    assert status["outcome"] == "refused"
    assert "There is no unit" in status["message"]
    assert status["unit"] is None


def test_puts_the_old_port_back_when_the_server_does_not_start(host: Host) -> None:
    host.environment["FAKE_SICK_TEXT"] = ":9000:8737"
    host.request("kind=port\nvalue=9000\n")

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    assert host.publish_line() == "PublishPort=127.0.0.1:8737:8737"
    assert host.restarts() == ["with PublishPort=127.0.0.1:9000:8737", "with PublishPort=127.0.0.1:8737:8737"]
    status = host.status()
    assert status["outcome"] == "failed"
    assert status["message"] == "The server did not start on port 9000; it is back on port 8737."
    assert status["unit"]["port"] == 8737
    assert_left_nothing_behind(host)


def test_a_failed_reload_puts_the_old_port_back(host: Host) -> None:
    host.environment["FAKE_RELOAD_FAILS"] = "1"
    host.request("kind=port\nvalue=9000\n")

    run_helper(host)

    assert host.publish_line() == "PublishPort=127.0.0.1:8737:8737"
    assert host.status()["outcome"] == "failed"
    assert any("systemd did not reload its units" in line for line in host.status()["log"])


def test_puts_the_old_unit_back_when_stopped_halfway(host: Host, tmp_path: Path) -> None:
    hold = tmp_path / "hold"
    host.environment["FAKE_HOLD_HEALTH"] = str(hold)
    host.request("kind=port\nvalue=9000\n")
    helper = subprocess.Popen(["sh", str(SCRIPT)], env=host.environment)
    try:
        deadline = time.monotonic() + 10
        while not Path(f"{hold}.waiting").exists():  # restarted on the new port, waiting for its health check
            assert time.monotonic() < deadline, "the helper never waited for the health check"
            time.sleep(0.05)
        assert host.status()["state"] == "working"

        helper.send_signal(signal.SIGTERM)  # as systemctl stop does
        Path(f"{hold}.release").touch()
        helper.wait(timeout=10)
    finally:
        helper.kill()

    assert host.publish_line() == "PublishPort=127.0.0.1:8737:8737"
    assert host.restarts() == ["with PublishPort=127.0.0.1:9000:8737", "with PublishPort=127.0.0.1:8737:8737"]
    status = host.status()
    assert status["state"] == "idle"
    assert status["outcome"] == "failed"
    assert "stopped halfway" in status["message"]
    assert_left_nothing_behind(host)


def test_escapes_what_it_repeats(host: Host) -> None:
    host.request('id=a"b\nkind=port\nvalue=9"0\\0\x07\n')

    run_helper(host)

    status = host.status()  # still JSON
    assert status["request"] == {"id": None, "kind": "port", "value": '9"0\\0'}  # an id of other characters is dropped
    assert status["message"] == '9"0\\0 is not a port number.'


# The container can write anything into the shared folder: none of it may make the helper read or write elsewhere.

def test_refuses_a_request_that_is_a_link(host: Host, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("kind=port\nvalue=9000\nsecret-words\n")
    host.shared.mkdir(parents=True)
    (host.shared / "request").symlink_to(secret)

    run_helper(host)

    status = host.status()
    assert status["outcome"] == "refused"
    assert status["message"] == "The request is not a small plain file."
    assert "secret-words" not in (host.shared / "status.json").read_text()
    assert "secret-words" not in host.log_file.read_text()
    assert secret.read_text() == "kind=port\nvalue=9000\nsecret-words\n"
    assert host.restarts() == []


@pytest.mark.parametrize("kind", ["a_fifo", "too_large"])
def test_refuses_a_request_it_cannot_read_safely(host: Host, kind: str) -> None:
    host.shared.mkdir(parents=True)
    if kind == "a_fifo":
        os.mkfifo(host.shared / "request")  # reading it would wait for ever
    else:
        host.request("kind=port\nvalue=9000\n" + "#" * 5000)

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    assert host.status()["outcome"] == "refused"
    assert host.restarts() == []


@pytest.mark.parametrize("target", ["a_file", "a_folder"])
def test_replaces_a_link_put_in_place_of_its_status(host: Host, tmp_path: Path, target: str) -> None:
    elsewhere = tmp_path / "elsewhere"
    if target == "a_file":
        elsewhere.write_text("left alone")
    else:
        elsewhere.mkdir()
    host.shared.mkdir(parents=True)
    (host.shared / "status.json").symlink_to(elsewhere)

    run_helper(host)

    assert not (host.shared / "status.json").is_symlink()
    assert host.status()["helper_version"] == 1
    if target == "a_file":
        assert elsewhere.read_text() == "left alone"
    else:
        assert not any(elsewhere.iterdir())


# Moving the library or the database folder

def assert_unit_has_library(host: Host, library: Path, data: Path) -> None:
    lines = host.unit_file.read_text().splitlines()
    assert f"Volume={library}:/library:Z" in lines
    assert f"Volume={data}:/data:Z" in lines
    assert f"Environment=PHOTOBOOK_HOST_LIBRARY_DIR={library}" in lines


def test_moves_the_library_on_the_same_disk_by_renaming_it(host: Host) -> None:
    new = host.home / "Photos"
    host.request(f"id=7\nkind=library_dir\nvalue={new}\n")

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    assert files_in(new) == LIBRARY_FILES  # with the database inside it
    assert not host.library.exists()
    assert_unit_has_library(host, new, new / ".photobook")  # the database follows
    calls = host.calls()
    assert calls.index("systemctl --user stop photobook-db") < calls.index("systemctl --user restart photobook-db")
    assert not any(call.startswith("cp -R") for call in calls)
    assert host.restarted_libraries() == [str(new)]
    status = host.status()
    assert status["outcome"] == "done"
    assert status["message"] == f"The library is now in {new}."
    assert status["phase"] is None
    assert status["unit"]["library_dir"] == str(new)
    assert status["unit"]["data_dir"] == str(new / ".photobook")
    assert any(f"moving the library from {host.library} to {new} (rename)" in line for line in status["log"])
    assert_left_nothing_behind(host)


def test_moves_into_an_empty_folder_that_exists(host: Host) -> None:
    new = host.home / "Photos"
    new.mkdir()
    host.request(f"kind=library_dir\nvalue={new}\n")

    run_helper(host)

    assert host.status()["outcome"] == "done"
    assert files_in(new) == LIBRARY_FILES


def test_moves_the_database_out_of_the_library(host: Host) -> None:
    new = host.home / "database"
    host.request(f"kind=data_dir\nvalue={new}\n")

    run_helper(host)

    assert host.status()["message"] == f"The database is now in {new}."
    assert files_in(new) == {"photobook.sqlite3": b"SQLite format 3\x00", "thumbnails/0a1b.webp": b"RIFF a thumbnail"}
    assert files_in(host.library) == {"a.jpg": b"\xff\xd8 a photo", "trip/b.jpg": b"\xff\xd8 another photo"}
    assert_unit_has_library(host, host.library, new)


def test_follows_links_in_the_folder_asked_for(host: Host) -> None:
    (host.home / "disk").mkdir()
    (host.home / "shortcut").symlink_to(host.home / "disk")
    host.request(f"kind=library_dir\nvalue={host.home}/shortcut/../shortcut/Photos\n")

    run_helper(host)

    assert host.status()["outcome"] == "done"
    assert files_in(host.home / "disk" / "Photos") == LIBRARY_FILES
    assert_unit_has_library(host, host.home / "disk" / "Photos", host.home / "disk" / "Photos" / ".photobook")


def test_moves_the_library_of_the_example_unit(host: Host) -> None:
    host.unit_file.write_text(EXAMPLE_UNIT.read_text())  # %h, and the database in a Podman volume
    host.library.rename(host.home / "Pictures" / "photobook-library")
    new = host.home / "Photos"
    host.request(f"kind=library_dir\nvalue={new}\n")

    run_helper(host)

    assert host.status()["outcome"] == "done"
    lines = host.unit_file.read_text().splitlines()
    assert f"Volume={new}:/library:Z" in lines
    assert f"Environment=PHOTOBOOK_HOST_LIBRARY_DIR={new}" in lines
    assert "Volume=photobook-data:/data" in lines


def test_copies_the_library_to_another_disk(host: Host) -> None:
    host.environment["FAKE_OTHER_DISK"] = str(host.home / "disk")
    (host.home / "disk").mkdir()
    new = host.home / "disk" / "Photos"
    host.request(f"kind=library_dir\nvalue={new}\n")

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    assert files_in(new) == LIBRARY_FILES
    assert not host.library.exists()  # removed once the server ran with the copy
    assert_unit_has_library(host, new, new / ".photobook")
    calls = host.calls()
    copied = next(i for i, call in enumerate(calls) if call.startswith("cp -R"))
    stopped = calls.index("systemctl --user stop photobook-db")
    assert stopped < copied < calls.index("systemctl --user restart photobook-db")
    status = host.status()
    assert status["outcome"] == "done"
    assert any("(copy)" in line for line in status["log"])
    assert_left_nothing_behind(host)


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        pytest.param({"FAKE_COPY_FAILS": "1"}, "Copying the library to {new} failed; it stays in {old}.",
                     id="the_copy_fails"),
        pytest.param({"FAKE_COPY_CORRUPTS": "1"}, "The copy in {new} differs from {old}; the library stays in {old}.",
                     id="the_copy_differs"),
        pytest.param({"FAKE_SICK_TEXT": "/disk/Photos:/library"},
                     "The server did not start with the library in {new}; it is back in {old}.",
                     id="the_server_does_not_start"),
    ],
)
@pytest.mark.parametrize("new_existed", [False, True])
def test_a_failed_copy_keeps_the_library_where_it_was(
    host: Host, environment: dict[str, str], message: str, new_existed: bool
) -> None:
    unit_before = host.unit_file.read_text()
    host.environment |= environment | {"FAKE_OTHER_DISK": str(host.home / "disk")}
    (host.home / "disk").mkdir()
    new = host.home / "disk" / "Photos"
    if new_existed:
        new.mkdir()
    host.request(f"kind=library_dir\nvalue={new}\n")

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    status = host.status()
    assert status["outcome"] == "failed"
    assert status["message"] == message.format(new=new, old=host.library)
    assert files_in(host.library) == LIBRARY_FILES
    assert host.unit_file.read_text() == unit_before
    assert host.restarted_libraries()[-1] == str(host.library)  # the server runs again, with the old folder
    if new_existed:
        assert new.is_dir() and not any(new.iterdir())  # emptied, not removed
    else:
        assert not new.exists()
    assert_left_nothing_behind(host)


@pytest.mark.parametrize("new_existed", [False, True])
def test_renames_the_library_back_when_the_server_does_not_start(host: Host, new_existed: bool) -> None:
    unit_before = host.unit_file.read_text()
    new = host.home / "Photos"
    if new_existed:
        new.mkdir()
    host.environment["FAKE_SICK_TEXT"] = f"{new}:/library"
    host.request(f"kind=library_dir\nvalue={new}\n")

    run_helper(host)

    status = host.status()
    assert status["outcome"] == "failed"
    assert status["message"] == f"The server did not start with the library in {new}; it is back in {host.library}."
    assert files_in(host.library) == LIBRARY_FILES
    assert host.unit_file.read_text() == unit_before
    assert host.restarted_libraries() == [str(new), str(host.library)]
    assert new.is_dir() == new_existed


def test_renames_the_library_back_when_stopped_halfway(host: Host, tmp_path: Path) -> None:
    unit_before = host.unit_file.read_text()
    hold = tmp_path / "hold"
    host.environment["FAKE_HOLD_HEALTH"] = str(hold)
    new = host.home / "Photos"
    host.request(f"kind=library_dir\nvalue={new}\n")
    helper = subprocess.Popen(["sh", str(SCRIPT)], env=host.environment)
    try:
        deadline = time.monotonic() + 10
        while not Path(f"{hold}.waiting").exists():  # moved, restarted, waiting for the health check
            assert time.monotonic() < deadline, "the helper never waited for the health check"
            time.sleep(0.05)
        assert host.status()["phase"] == "starting"

        helper.send_signal(signal.SIGTERM)
        Path(f"{hold}.release").touch()
        helper.wait(timeout=10)
    finally:
        helper.kill()

    assert files_in(host.library) == LIBRARY_FILES
    assert not new.exists()
    assert host.unit_file.read_text() == unit_before
    assert host.restarted_libraries() == [str(new), str(host.library)]
    status = host.status()
    assert status["outcome"] == "failed"
    assert "stopped halfway" in status["message"]
    assert_left_nothing_behind(host)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        pytest.param("Photos", "Photos is not an absolute path.", id="relative"),
        pytest.param("/opt/library", "must go into your home folder, /mnt, /media, /run/media or /srv",
                     id="outside_the_allowed_folders"),
        pytest.param("{home}/../outside", "must go into your home folder", id="out_through_dot_dot"),
        pytest.param("{home}/out/library", "must go into your home folder", id="out_through_a_link"),
        pytest.param("{home}/my photos", "cannot contain spaces", id="a_space"),
        pytest.param("{home}/a:b", "cannot contain spaces", id="a_colon"),
        pytest.param("{home}/100%", "cannot contain spaces", id="a_percent_sign"),
        pytest.param("{home}/full", "{home}/full is not an empty folder.", id="not_empty"),
        pytest.param("{home}/file", "{home}/file is not an empty folder.", id="a_file"),
        pytest.param("{home}/Pictures/library", "The library is in {home}/Pictures/library already.", id="the_same"),
        pytest.param("{home}/Pictures/library/sub", "cannot move into a folder inside itself", id="inside_itself"),
    ],
)
def test_refuses_a_folder_and_changes_nothing(host: Host, tmp_path: Path, value: str, message: str) -> None:
    (tmp_path / "outside").mkdir()
    (host.home / "out").symlink_to(tmp_path / "outside")
    (host.home / "full").mkdir()
    (host.home / "full" / "kept.txt").write_text("mine")
    (host.home / "file").write_text("mine")
    unit_before = host.unit_file.read_text()
    host.request(f"kind=library_dir\nvalue={value.format(home=host.home)}\n")

    result = run_helper(host)

    assert result.returncode == 0, result.stderr
    status = host.status()
    assert status["outcome"] == "refused"
    assert message.format(home=host.home) in status["message"]
    assert host.unit_file.read_text() == unit_before
    assert files_in(host.library) == LIBRARY_FILES
    assert not any(call.startswith("systemctl") for call in host.calls())
    assert sorted(path.name for path in (tmp_path / "outside").iterdir()) == []
    assert (host.home / "full" / "kept.txt").read_text() == "mine"


def test_refuses_to_put_the_library_into_the_database_folder(host: Host) -> None:
    host.request(f"kind=data_dir\nvalue={host.home}/database\n")
    run_helper(host)
    host.request(f"kind=library_dir\nvalue={host.home}/database/library\n")

    run_helper(host)

    assert host.status()["message"] == "The library cannot go into the database folder."


def test_refuses_to_move_a_database_in_a_podman_volume(host: Host) -> None:
    host.unit_file.write_text(EXAMPLE_UNIT.read_text())
    host.request(f"kind=data_dir\nvalue={host.home}/database\n")

    run_helper(host)

    assert host.status()["message"] == "The database is in the Podman volume photobook-data; move it by hand."


def test_refuses_a_library_folder_that_is_gone(host: Host) -> None:
    for path in sorted(host.library.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    host.library.rmdir()
    host.request(f"kind=library_dir\nvalue={host.home}/Photos\n")

    run_helper(host)

    assert host.status()["message"] == f"The library folder {host.library} does not exist."
    assert not (host.home / "Photos").exists()


def test_refuses_another_disk_without_room(host: Host) -> None:
    host.environment |= {"FAKE_OTHER_DISK": str(host.home / "disk"), "FAKE_FREE_KB": "51200"}
    (host.home / "disk").mkdir()
    host.request(f"kind=library_dir\nvalue={host.home}/disk/Photos\n")

    run_helper(host)

    status = host.status()
    assert status["outcome"] == "refused"
    assert status["message"] == f"There is not enough room for the library in {host.home}/disk/Photos: " \
        "100 MB needed, 50 MB free."
    assert not (host.home / "disk" / "Photos").exists()
    assert not any(call.startswith("systemctl") for call in host.calls())


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_refuses_a_folder_it_cannot_write_in(host: Host) -> None:
    locked = host.home / "locked"
    locked.mkdir(mode=0o555)
    host.request(f"kind=library_dir\nvalue={locked}/Photos\n")

    run_helper(host)

    assert "not allowed to write there" in host.status()["message"]
    assert files_in(host.library) == LIBRARY_FILES
    assert not any(call.startswith("systemctl") for call in host.calls())


def test_refuses_a_move_quadlet_does_not_accept(host: Host) -> None:
    host.environment["FAKE_QUADLET_REFUSES"] = "1"
    host.request(f"kind=library_dir\nvalue={host.home}/Photos\n")

    run_helper(host)

    assert "Quadlet does not accept the unit with the library" in host.status()["message"]
    assert files_in(host.library) == LIBRARY_FILES
    assert not (host.home / "Photos").exists()


def test_shows_how_much_is_copied(host: Host, tmp_path: Path) -> None:
    hold = tmp_path / "hold"
    host.environment |= {"FAKE_OTHER_DISK": str(host.home / "disk"), "FAKE_HOLD_COPY": str(hold)}
    (host.home / "disk").mkdir()
    host.request(f"kind=library_dir\nvalue={host.home}/disk/Photos\n")
    helper = subprocess.Popen(["sh", str(SCRIPT)], env=host.environment)
    try:
        wait_for(lambda: host.progress_done() > 0, "showed progress")
        status = host.status()
        assert status["phase"] == "copying"
        # Bytes of the files, a.jpg copied so far
        assert status["progress"] == {"done": len(LIBRARY_FILES["a.jpg"]),
                                      "total": sum(len(content) for content in LIBRARY_FILES.values())}
        Path(f"{hold}.release").touch()
        assert helper.wait(timeout=10) == 0
    finally:
        helper.kill()

    status = host.status()
    assert status["outcome"] == "done"
    assert status["progress"] is None


def test_shows_how_much_is_checked(host: Host, tmp_path: Path) -> None:
    hold = tmp_path / "hold"
    new = host.home / "disk" / "Photos"
    host.environment |= {"FAKE_OTHER_DISK": str(host.home / "disk"), "FAKE_HOLD_CHECK": str(hold),
                         "FAKE_HOLD_CHECK_IN": str(new)}
    (host.home / "disk").mkdir()
    host.request(f"kind=library_dir\nvalue={new}\n")
    helper = subprocess.Popen(["sh", str(SCRIPT)], env=host.environment)
    try:
        wait_for(lambda: Path(f"{hold}.waiting").exists(), "checked the copy")
        wait_for(lambda: host.progress_done() > 0, "showed progress")
        status = host.status()
        assert status["phase"] == "checking"
        assert status["progress"] == {"done": len(LIBRARY_FILES), "total": 2 * len(LIBRARY_FILES)}  # the old folder
        Path(f"{hold}.release").touch()
        assert helper.wait(timeout=10) == 0
    finally:
        helper.kill()

    assert host.status()["outcome"] == "done"


def test_stops_the_copy_when_stopped_halfway(host: Host, tmp_path: Path) -> None:
    unit_before = host.unit_file.read_text()
    hold = tmp_path / "hold"
    new = host.home / "disk" / "Photos"
    host.environment |= {"FAKE_OTHER_DISK": str(host.home / "disk"), "FAKE_HOLD_COPY": str(hold)}
    (host.home / "disk").mkdir()
    host.request(f"kind=library_dir\nvalue={new}\n")
    helper = subprocess.Popen(["sh", str(SCRIPT)], env=host.environment)
    try:
        wait_for(lambda: Path(f"{hold}.waiting").exists(), "began copying")
        helper.send_signal(signal.SIGTERM)
        helper.wait(timeout=10)
    finally:
        helper.kill()
    Path(f"{hold}.release").touch()  # a copy still running would go on now
    time.sleep(0.5)

    assert not new.exists()
    assert files_in(host.library) == LIBRARY_FILES
    assert host.unit_file.read_text() == unit_before
    assert host.restarted_libraries() == [str(host.library)]
    status = host.status()
    assert status["outcome"] == "failed"
    assert "stopped halfway" in status["message"]
    assert status["progress"] is None
