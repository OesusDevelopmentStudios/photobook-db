# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""deploy/install.sh, run with sh against fake podman, systemctl, loginctl, curl and id, in a temporary home
folder: what it asks, the unit file it writes and what it starts. Nothing here touches the real system."""

import fcntl
import os
import pty
import select
import shutil
import subprocess
import termios
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "install.sh"
HOST_FILES = SCRIPT.parent / "host"  # the host helper, as the image carries it
SETUP_CODE = "k7Qx2m"
# As the server writes it on its first start
SETUP_LOG_LINE = (
    f"No admin account exists yet. Create it at /admin/setup on this server with the setup code {SETUP_CODE}"
)

FAKE_COMMANDS = {
    "podman": f"""
case $1 in
    --version) echo "podman version ${{FAKE_PODMAN_VERSION:-5.6.0}}" ;;
    logs) echo "{SETUP_LOG_LINE}" ;;
    run)  # run --rm --entrypoint cat <image> <file of the host helper>
        [ -z "${{FAKE_IMAGE_WITHOUT_HELPER:-}}" ] || exit 1
        for file; do :; done
        cat "{HOST_FILES}/$(basename "$file")" ;;
esac
""",
    # is-failed: the service has not failed
    "systemctl": """
case $* in
    *is-failed*) exit 1 ;;
esac
""",
    "loginctl": """
case $1 in
    show-user) echo "${FAKE_LINGER:-no}" ;;
esac
""",
    "curl": "",  # the server answers at once
    "id": 'echo "${FAKE_UID:-1000}"',
}


@dataclass
class Machine:
    """A computer as the script sees it: a home folder, and the commands it calls."""

    home: Path
    environment: dict[str, str]
    calls_file: Path

    @property
    def unit_file(self) -> Path:
        return self.home / ".config" / "containers" / "systemd" / "photobook-db.container"

    @property
    def helper(self) -> Path:
        return self.home / ".local" / "libexec" / "photobook-db" / "manage.sh"

    @property
    def linger_note(self) -> Path:
        return self.home / ".local" / "share" / "photobook-db" / "linger"

    def linger_changes(self) -> list[str]:
        return [call for call in self.calls() if call in ("loginctl enable-linger", "loginctl disable-linger")]

    @property
    def systemd_user_dir(self) -> Path:
        return self.home / ".config" / "systemd" / "user"

    def unit_lines(self) -> list[str]:
        return [line for line in self.unit_file.read_text().splitlines() if line and not line.startswith("#")]

    def calls(self) -> list[str]:
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    home = tmp_path / "home"
    home.mkdir()
    fakes = tmp_path / "bin"
    fakes.mkdir()
    calls_file = tmp_path / "calls"
    for name, body in FAKE_COMMANDS.items():
        fake = fakes / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "$FAKE_CALLS"\n{body}\n')
        fake.chmod(0o755)

    environment = {
        "PATH": f"{fakes}:/usr/bin:/bin",
        "HOME": str(home),
        "FAKE_CALLS": str(calls_file),
        "LANG": "C.UTF-8",
    }
    return Machine(home, environment, calls_file)


def install(machine: Machine, *options: str) -> subprocess.CompletedProcess[str]:
    """Without a terminal, as under a CI job: only options and --yes."""
    return subprocess.run(
        ["sh", str(SCRIPT), *options],
        env=machine.environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        start_new_session=True,  # no controlling terminal: /dev/tty cannot be opened
        timeout=30,
    )


def install_answering(machine: Machine, answers: list[str], *options: str) -> tuple[int, str]:
    """In a terminal of its own, as under `curl … | sh`, typing the answers in order. The exit code and what
    the terminal showed."""
    main, terminal = pty.openpty()
    process = subprocess.Popen(
        ["sh", str(SCRIPT), *options],
        env=machine.environment,
        stdin=terminal,
        stdout=terminal,
        stderr=terminal,
        start_new_session=True,
        preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),  # the terminal becomes /dev/tty
    )
    os.close(terminal)
    os.write(main, "".join(answer + "\n" for answer in answers).encode())
    shown = b""
    while True:
        if not select.select([main], [], [], 30)[0]:  # still asking: more questions than answers
            process.kill()
            os.close(main)
            raise AssertionError(f"install.sh waits for an answer:\n{shown.decode(errors='replace')}")

        try:
            output = os.read(main, 4096)
        except OSError:  # the script ended and closed the terminal
            break
        if not output:
            break
        shown += output

    os.close(main)
    return process.wait(timeout=30), shown.decode(errors="replace")


def test_installs_with_the_defaults(machine: Machine) -> None:
    library = machine.home / "Pictures" / "photobook-library"

    result = install(machine, "--yes")

    assert result.returncode == 0, result.stderr
    lines = machine.unit_lines()
    assert "Image=ghcr.io/oesusdevelopmentstudios/photobook-db:latest" in lines
    assert "AutoUpdate=registry" in lines
    assert "PublishPort=127.0.0.1:8737:8737" in lines  # only this computer
    assert f"Volume={library}:/library:Z" in lines
    assert f"Volume={library}/.photobook:/data:Z" in lines
    if Path("/etc/machine-id").exists():
        assert "Volume=/etc/machine-id:/run/host/machine-id:ro" in lines
        assert f"Environment=PHOTOBOOK_HOST_LIBRARY_DIR={library}" in lines
    assert (library / ".photobook").is_dir()
    calls = machine.calls()
    assert calls.index("systemctl --user daemon-reload") < calls.index("systemctl --user restart photobook-db")
    assert "loginctl enable-linger" in calls  # starts at boot
    assert machine.linger_note.exists()  # so that a later run may offer to turn it off
    assert "WantedBy=default.target" in lines
    assert f"http://localhost:8737/admin/setup with the setup code {SETUP_CODE}" in result.stdout


def test_adds_the_host_helper(machine: Machine) -> None:
    result = install(machine, "--yes")

    assert result.returncode == 0, result.stderr
    lines = machine.unit_lines()
    manage_dir = machine.home / ".local" / "share" / "photobook-db" / "manage"
    assert f"Volume={manage_dir}:/manage:Z" in lines
    assert manage_dir.is_dir()
    # The startup check is the usual one, made every 2 seconds until the first answer.
    health = next(line.removeprefix("HealthCmd=") for line in lines if line.startswith("HealthCmd="))
    assert f"HealthStartupCmd={health}" in lines
    assert "HealthStartupInterval=2s" in lines

    assert machine.helper.read_text() == (HOST_FILES / "manage.sh").read_text()
    assert os.access(machine.helper, os.X_OK)
    for unit in ["photobook-db-manage.path", "photobook-db-manage.service"]:
        assert (machine.systemd_user_dir / unit).read_text() == (HOST_FILES / unit).read_text()
    assert not list(machine.home.rglob("*.new"))

    calls = machine.calls()
    copy = "podman run --rm --entrypoint cat ghcr.io/oesusdevelopmentstudios/photobook-db:latest"
    assert f"{copy} /usr/share/photobook-db/host/manage.sh" in calls
    started = calls.index("systemctl --user restart photobook-db")  # the image is there once the server started
    enabled = calls.index("systemctl --user enable --now photobook-db-manage.path")
    assert started < calls.index(f"{copy} /usr/share/photobook-db/host/manage.sh") < enabled
    assert "systemctl --user daemon-reload" in calls[started:enabled]  # the new units
    assert calls[enabled + 1] == "systemctl --user start photobook-db-manage.service"  # its first status
    assert f"Added the host helper for Server Management in the web admin: {machine.helper}" in result.stdout


def test_installs_a_release_without_the_helper(machine: Machine) -> None:
    machine.environment["FAKE_IMAGE_WITHOUT_HELPER"] = "1"

    result = install(machine, "--yes", "--version", "0.2.0")

    assert result.returncode == 0, result.stderr
    assert "Image=ghcr.io/oesusdevelopmentstudios/photobook-db:0.2.0" in machine.unit_lines()
    assert not machine.helper.exists()
    assert not machine.systemd_user_dir.exists() or not any(machine.systemd_user_dir.iterdir())
    assert not any("photobook-db-manage" in call for call in machine.calls())
    assert "has no helper for Server Management" in result.stdout
    assert "photobook-db runs at http://localhost:8737" in result.stdout


QUADLET = shutil.which("quadlet") or next(
    (path for path in ["/usr/libexec/podman/quadlet", "/usr/lib/podman/quadlet"] if os.access(path, os.X_OK)), None
)


@pytest.mark.skipif(QUADLET is None, reason="Podman's quadlet is not installed")
def test_quadlet_accepts_the_unit(machine: Machine) -> None:
    install(machine, "--yes", "--lan")

    # Only reads the unit and prints the service it would make.
    generated = subprocess.run(
        [QUADLET, "-dryrun", "-user"],
        env={**machine.environment, "QUADLET_UNIT_DIRS": str(machine.unit_file.parent)},
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert generated.returncode == 0, generated.stderr
    assert "---photobook-db.service---" in generated.stdout
    assert "--health-startup-interval 2s" in generated.stdout
    assert ":/manage:Z" in generated.stdout


def test_takes_every_answer_as_an_option(machine: Machine, tmp_path: Path) -> None:
    library = tmp_path / "library"

    result = install(
        machine, "--yes", "--library", str(library), "--database", str(tmp_path / "database"),
        "--port", "9000", "--lan", "--no-boot", "--version", "v0.1.0",
    )

    assert result.returncode == 0, result.stderr
    lines = machine.unit_lines()
    assert "Image=ghcr.io/oesusdevelopmentstudios/photobook-db:0.1.0" in lines
    assert "AutoUpdate=registry" not in lines  # a fixed release
    assert "PublishPort=9000:8737" in lines  # other devices too
    assert f"Volume={library}:/library:Z" in lines
    assert f"Volume={tmp_path / 'database'}:/data:Z" in lines
    assert machine.linger_changes() == []
    assert "http://localhost:9000/admin/setup" in result.stdout


def test_asks_in_the_terminal(machine: Machine, tmp_path: Path) -> None:
    # Library typed with ~; Enter for the database (in the library), the port and the LAN (no); no start at boot.
    code, shown = install_answering(machine, ["~/Photos", "", "", "", "n"])

    assert code == 0, shown
    assert f"Library folder, for the photos and videos (Default: {machine.home}/Pictures/photobook-library): " in shown
    assert "import" not in shown  # no import folder to ask for
    lines = machine.unit_lines()
    assert f"Volume={machine.home}/Photos:/library:Z" in lines
    assert f"Volume={machine.home}/Photos/.photobook:/data:Z" in lines
    assert "PublishPort=127.0.0.1:8737:8737" in lines
    assert machine.linger_changes() == []


def test_leaves_lingering_that_is_on_already(machine: Machine) -> None:
    machine.environment["FAKE_LINGER"] = "yes"

    assert install(machine, "--yes", "--boot").returncode == 0

    assert machine.linger_changes() == []
    assert not machine.linger_note.exists()  # not this script's doing
    assert "WantedBy=default.target" in machine.unit_lines()


def test_starts_at_login_without_turning_lingering_on(machine: Machine) -> None:
    # Enter for the library, database, port and LAN; start at boot, but no lingering
    code, shown = install_answering(machine, ["", "", "", "", "y", "n"])

    assert code == 0, shown
    assert "every service of yours" in shown
    assert machine.linger_changes() == []
    assert "WantedBy=default.target" in machine.unit_lines()


def test_waits_for_a_desktop_login_while_lingering_is_on_for_others(machine: Machine) -> None:
    machine.environment["FAKE_LINGER"] = "yes"

    result = install(machine, "--yes", "--no-boot")

    assert result.returncode == 0, result.stderr
    assert machine.linger_changes() == []  # never asked: something else turned it on
    assert "WantedBy=graphical-session.target" in machine.unit_lines()
    assert "when you log in to your desktop" in result.stdout


@pytest.mark.parametrize(("answer", "turned_off"), [("y", True), ("", False)])
def test_offers_to_turn_off_the_lingering_it_turned_on(machine: Machine, answer: str, turned_off: bool) -> None:
    assert install(machine, "--yes").returncode == 0
    machine.environment["FAKE_LINGER"] = "yes"
    machine.calls_file.unlink()

    code, shown = install_answering(machine, ["y", "", "", "", "", "n", answer])  # replace; ...; no start at boot

    assert code == 0, shown
    assert "turned it on" in shown and "Other services of yours may rely on it" in shown
    assert machine.linger_changes() == (["loginctl disable-linger"] if turned_off else [])
    assert machine.linger_note.exists() is not turned_off
    wanted_by = "default.target" if turned_off else "graphical-session.target"
    assert f"WantedBy={wanted_by}" in machine.unit_lines()


def test_says_how_to_find_out_why_the_server_did_not_start(machine: Machine, tmp_path: Path) -> None:
    failing = tmp_path / "bin" / "systemctl"
    failing.write_text(failing.read_text().replace("case $* in", "case $* in\n    *restart*) exit 1 ;;"))

    result = install(machine, "--yes")

    assert result.returncode != 0
    assert "journalctl --user -u photobook-db" in result.stderr


def test_offers_the_existing_units_answers(machine: Machine, tmp_path: Path) -> None:
    """Server Management may have changed them since; Enter keeps every one."""
    library = tmp_path / "library"
    first = install(
        machine, "--yes", "--library", str(library), "--database", str(tmp_path / "database"), "--port", "9000", "--lan"
    )
    assert first.returncode == 0, first.stderr

    code, shown = install_answering(machine, ["y", "", "", "", "", "", ""])  # replace, then Enter for each question

    assert code == 0, shown
    assert f"Library folder, for the photos and videos (Default: {library}): " in shown
    lines = machine.unit_lines()
    assert f"Volume={library}:/library:Z" in lines
    assert f"Volume={tmp_path / 'database'}:/data:Z" in lines
    assert "PublishPort=9000:8737" in lines


@pytest.mark.parametrize(
    ("environment", "options", "message"),
    [
        pytest.param({}, (), "--yes", id="needs_a_terminal_or_yes"),
        pytest.param({"FAKE_UID": "0"}, ("--yes",), "not as root", id="refuses_root"),
        # Quadlet in 4.5 knows no AutoUpdate=, which the unit has by default
        pytest.param({"FAKE_PODMAN_VERSION": "4.5.1"}, ("--yes",), "Podman 4.6", id="needs_podman_4_6"),
        *(pytest.param({}, ("--yes", "--library", library), "cannot contain",
                       id=f"refuses_a_folder_podman_cannot_mount-{library}")
          for library in ["/tmp/my photos", "/tmp/a:b", "/tmp/100%"]),
        *(pytest.param({}, ("--yes", "--port", port), "not a port number", id=f"refuses_a_wrong_port-{port}")
          for port in ["0", "70000", "http"]),
        pytest.param({}, ("--yes", "--import", "/srv/inbox"), "unknown option --import", id="has_no_import_folder"),
    ],
)
def test_refuses_and_writes_no_unit(
    machine: Machine, environment: dict[str, str], options: tuple[str, ...], message: str
) -> None:
    machine.environment |= environment

    result = install(machine, *options)

    assert result.returncode != 0
    assert message in result.stderr
    assert not machine.unit_file.exists()


def test_accepts_podman_4_6(machine: Machine) -> None:
    machine.environment["FAKE_PODMAN_VERSION"] = "4.6.0"

    result = install(machine, "--yes")

    assert result.returncode == 0, result.stderr
    assert machine.unit_file.exists()


def test_refuses_while_an_older_service_would_run_instead(machine: Machine) -> None:
    """A pipx install's photobook-db.service, which hides the one Quadlet makes."""
    machine.systemd_user_dir.mkdir(parents=True)
    old_service = machine.systemd_user_dir / "photobook-db.service"
    old_service.write_text("[Service]\nExecStart=%h/.local/bin/photobook-db serve\n")

    result = install(machine, "--yes")

    assert result.returncode != 0
    assert "an older photobook-db service is set up" in result.stderr
    assert "systemctl --user disable --now photobook-db" in result.stderr
    assert not machine.unit_file.exists()
    assert not any(call.startswith(("systemctl --user restart", "podman run")) for call in machine.calls())


def test_keeps_an_existing_unit_unless_asked_to_replace_it(machine: Machine) -> None:
    machine.unit_file.parent.mkdir(parents=True)
    machine.unit_file.write_text("[Container]\nImage=localhost/photobook-db:latest\n")

    kept = install(machine, "--yes")

    assert kept.returncode != 0
    assert "--replace" in kept.stderr
    assert "localhost/photobook-db" in machine.unit_file.read_text()

    replaced = install(machine, "--yes", "--replace")

    assert replaced.returncode == 0, replaced.stderr
    assert "Image=ghcr.io/oesusdevelopmentstudios/photobook-db:latest" in machine.unit_lines()
