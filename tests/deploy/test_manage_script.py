# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""deploy/host/manage.sh, the host helper, run with sh against fake podman, systemctl, quadlet and ss in a temporary
home folder: the requests it carries out, what it refuses, how it puts the old unit back, and that nothing the
container writes into the shared folder makes it act outside it."""

import json
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "host" / "manage.sh"
EXAMPLE_UNIT = Path(__file__).resolve().parents[2] / "deploy" / "photobook-db.container"

# The fake server is healthy unless its unit publishes FAKE_SICK_PORT; FAKE_HOLD_HEALTH makes the health check wait
# until a file <hold>.release exists.
FAKE_COMMANDS = {
    "podman": """
unit="$HOME/.config/containers/systemd/photobook-db.container"
if [ -n "${FAKE_HOLD_HEALTH:-}" ]; then
    touch "$FAKE_HOLD_HEALTH.waiting"
    until [ -e "$FAKE_HOLD_HEALTH.release" ]; do sleep 0.05; done
fi
if [ -n "${FAKE_SICK_PORT:-}" ] && grep -q ":$FAKE_SICK_PORT:8737\\$" "$unit"; then
    echo unhealthy
else
    echo healthy
fi
""",
    "systemctl": """
unit="$HOME/.config/containers/systemd/photobook-db.container"
case $* in
    *is-failed*) [ -n "${FAKE_SICK_PORT:-}" ] && grep -q ":$FAKE_SICK_PORT:8737\\$" "$unit" ;;
    *daemon-reload*) [ -z "${FAKE_RELOAD_FAILS:-}" ] ;;
    *restart*) echo "  with $(grep '^PublishPort=' "$unit")" >> "$FAKE_CALLS" ;;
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
    "Volume=/etc/machine-id:/run/host/machine-id:ro",
    "[Install]",
    "WantedBy=default.target",
]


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

    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []

    def restarts(self) -> list[str]:
        """The PublishPort of each restart, in order."""
        calls = self.calls()
        return [calls[i + 1].strip() for i, call in enumerate(calls) if call.endswith(" restart photobook-db")]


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
    return machine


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
    host.environment["FAKE_SICK_PORT"] = "9000"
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
