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
    # A computer suitable for auto tagging, unless a test says otherwise; memory and processor in FAKE_PROC
    "uname": 'echo "${FAKE_ARCHITECTURE:-x86_64}"',
    "nproc": 'echo "${FAKE_CORES:-8}"',
    "df": """
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/fake 100000000 1000 ${FAKE_FREE_KB:-50000000} 1% /"
""",
}
GIB_KB = 1024 * 1024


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

    def set_hardware(
        self, flags: str = "fpu sse avx avx2", memory_kb: int = 16 * GIB_KB, cores: int = 8, free_kb: int = 50 * GIB_KB
    ) -> None:
        """What the auto-tagging check finds: /proc/cpuinfo's flags, the memory, the cores, free space."""
        proc = Path(self.environment["PHOTOBOOK_PROC_DIR"])
        (proc / "cpuinfo").write_text(f"processor\t: 0\nflags\t\t: {flags}\nFeatures\t: {flags}\n")
        (proc / "meminfo").write_text(f"MemTotal:       {memory_kb} kB\nMemFree:  1024 kB\n")
        self.environment["FAKE_CORES"] = str(cores)
        self.environment["FAKE_FREE_KB"] = str(free_kb)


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

    proc = tmp_path / "proc"
    proc.mkdir()
    environment = {
        "PATH": f"{fakes}:/usr/bin:/bin",
        "HOME": str(home),
        "FAKE_CALLS": str(calls_file),
        "LANG": "C.UTF-8",
        "PHOTOBOOK_PROC_DIR": str(proc),
    }
    computer = Machine(home, environment, calls_file)
    computer.set_hardware()
    return computer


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
    code, shown = install_answering(machine, ["~/Photos", "", "", "", "n", ""])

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
    code, shown = install_answering(machine, ["", "", "", "", "y", "n", ""])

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

    # replace; ...; no start at boot; the lingering answer; no auto tagging
    code, shown = install_answering(machine, ["y", "", "", "", "", "n", answer, ""])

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

    code, shown = install_answering(machine, ["y", "", "", "", "", "", "", ""])  # replace, then Enter for each question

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


# The edition: standard, or the auto-tagging one (its image tags end in -autotag)

IMAGE = "ghcr.io/oesusdevelopmentstudios/photobook-db"
FORCE_LINE = "Environment=PHOTOBOOK_AUTO_TAGGING_FORCE=1"


def image_lines(machine: Machine) -> list[str]:
    return [line for line in machine.unit_lines() if line.startswith(("Image=", "AutoUpdate=", FORCE_LINE))]


def test_installs_the_standard_edition_by_default(machine: Machine) -> None:
    result = install(machine, "--yes")

    assert result.returncode == 0, result.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:latest", "AutoUpdate=registry"]
    assert "Tagging page" not in result.stdout


def test_installs_the_auto_tagging_edition(machine: Machine) -> None:
    result = install(machine, "--yes", "--auto-tagging")

    assert result.returncode == 0, result.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:latest-autotag", "AutoUpdate=registry"]
    assert "not recommended" not in result.stdout
    assert "Auto tagging starts per category, on the web admin's Tagging page." in result.stdout
    assert f"podman run --rm --entrypoint cat {IMAGE}:latest-autotag /usr/share/photobook-db/host/manage.sh" \
        in machine.calls()  # its own helper


@pytest.mark.parametrize(("version", "tag"), [("0.3.3", "0.3.3-autotag"), ("v0.4.1", "0.4.1-autotag"),
                                              ("0.3", "0.3-autotag"), ("1.0.0", "1.0.0-autotag")])
def test_a_fixed_release_of_the_auto_tagging_edition(machine: Machine, version: str, tag: str) -> None:
    result = install(machine, "--yes", "--auto-tagging", "--version", version)

    assert result.returncode == 0, result.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:{tag}"]


@pytest.mark.parametrize("version", ["0.3.2", "0.2.5", "0.2"])
def test_refuses_auto_tagging_before_it_existed(machine: Machine, version: str) -> None:
    result = install(machine, "--yes", "--auto-tagging", "--version", version)

    assert result.returncode != 0
    assert f"error: auto tagging comes with photobook-db 0.3.3; {version} has none" in result.stderr
    assert not machine.unit_file.exists()


def test_a_release_before_auto_tagging_does_not_ask(machine: Machine) -> None:
    code, shown = install_answering(machine, ["", "", "", "", "n"], "--version", "0.3.2")  # no answer for auto tagging

    assert code == 0, shown
    assert "Tag photos and videos automatically?" not in shown
    assert image_lines(machine) == [f"Image={IMAGE}:0.3.2"]


def test_an_auto_tagging_unit_gets_the_standard_edition_of_a_release_before_auto_tagging(machine: Machine) -> None:
    assert install(machine, "--yes", "--auto-tagging").returncode == 0

    result = install(machine, "--yes", "--replace", "--version", "0.3.2")

    assert result.returncode == 0, result.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:0.3.2"]
    assert "photobook-db 0.3.2 has no auto tagging: the server gets the standard edition." in result.stdout


@pytest.mark.parametrize(("answer", "tag"), [("y", "latest-autotag"), ("", "latest")])
def test_asks_whether_to_tag_automatically(machine: Machine, answer: str, tag: str) -> None:
    code, shown = install_answering(machine, ["", "", "", "", "n", answer])

    assert code == 0, shown
    assert "Tag photos and videos automatically? (Default: no)" in shown
    assert image_lines(machine)[0] == f"Image={IMAGE}:{tag}"


WEAK = {"flags": "fpu sse avx", "memory_kb": 3 * GIB_KB, "cores": 2, "free_kb": GIB_KB // 2}
WEAK_LINES = [
    "  Processor: no AVX2", "  Cores: 2 of 4", "  Memory: 3.0 GB of 4.0 GB", "  Free disk space: 0.5 GB of 1.0 GB"
]


def test_on_a_weak_computer_it_warns_and_asks_with_default_no(machine: Machine) -> None:
    machine.set_hardware(**WEAK)

    code, shown = install_answering(machine, ["", "", "", "", "n", ""])

    assert code == 0, shown
    warning = "Auto tagging is not recommended on this computer; it may work, but slowly:\n" + "\n".join(WEAK_LINES)
    assert warning in shown.replace("\r", "")
    assert "Tag photos and videos automatically? (Default: no)" in shown
    assert image_lines(machine)[0] == f"Image={IMAGE}:latest"


def test_on_a_weak_computer_the_option_warns_and_goes_on(machine: Machine) -> None:
    machine.set_hardware(**WEAK)

    result = install(machine, "--yes", "--auto-tagging")

    assert result.returncode == 0, result.stderr
    assert "\n".join(WEAK_LINES) in result.stdout
    assert image_lines(machine)[0] == f"Image={IMAGE}:latest-autotag"


def test_no_warning_without_auto_tagging(machine: Machine) -> None:
    machine.set_hardware(**WEAK)

    result = install(machine, "--yes", "--no-auto-tagging")

    assert result.returncode == 0, result.stderr
    assert "auto tagging" not in result.stdout.lower()


@pytest.mark.parametrize(("architecture", "flags", "lacks"), [
    ("aarch64", "fp asimd asimddp", None),
    ("aarch64", "fp asimd", "Processor: no ASIMDDP"),
    ("riscv64", "", "Processor: riscv64"),
])
def test_checks_the_processor_of_each_architecture(
    machine: Machine, architecture: str, flags: str, lacks: str | None
) -> None:
    machine.environment["FAKE_ARCHITECTURE"] = architecture
    machine.set_hardware(flags=flags)

    result = install(machine, "--yes", "--auto-tagging")

    assert result.returncode == 0, result.stderr
    assert ("not recommended" in result.stdout) == (lacks is not None)
    assert lacks is None or f"  {lacks}\n" in result.stdout


# Under 2 GB of memory it is not possible, unless forced; the server is told so too.

def test_under_2_gb_the_option_is_refused(machine: Machine) -> None:
    machine.set_hardware(memory_kb=GIB_KB)

    result = install(machine, "--yes", "--auto-tagging")

    assert result.returncode != 0
    assert "error: auto tagging is not possible on this computer: Memory: 1.0 GB, at least 2.0 GB" in result.stderr
    assert "--force-auto-tagging installs it anyway" in result.stderr
    assert not machine.unit_file.exists()


def test_under_2_gb_it_does_not_ask(machine: Machine) -> None:
    machine.set_hardware(memory_kb=GIB_KB)

    code, shown = install_answering(machine, ["", "", "", "", "n"])  # no answer for auto tagging

    assert code == 0, shown
    assert "Auto tagging is not possible on this computer (--force-auto-tagging installs it anyway):" in shown
    assert "Tag photos and videos automatically?" not in shown
    assert image_lines(machine)[0] == f"Image={IMAGE}:latest"


def test_forced_under_2_gb_it_installs_and_tells_the_server(machine: Machine) -> None:
    machine.set_hardware(memory_kb=GIB_KB)

    result = install(machine, "--yes", "--force-auto-tagging")

    assert result.returncode == 0, result.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:latest-autotag", "AutoUpdate=registry", FORCE_LINE]
    assert "Memory: 1.0 GB, at least 2.0 GB" in result.stdout  # still says what it lacks


# Running it again: the edition the unit has stays the default, and it switches both ways.

def test_the_units_edition_stays_whatever_the_computer_lacks(machine: Machine) -> None:
    assert install(machine, "--yes", "--auto-tagging").returncode == 0
    machine.set_hardware(**WEAK)

    code, shown = install_answering(machine, ["y", "", "", "", "", "n", ""])  # replace; …; Enter for auto tagging

    assert code == 0, shown
    assert "Tag photos and videos automatically? (Default: yes)" in shown
    assert image_lines(machine)[0] == f"Image={IMAGE}:latest-autotag"


def test_an_auto_tagging_unit_under_2_gb_stays_but_is_told_it_tags_nothing(machine: Machine) -> None:
    assert install(machine, "--yes", "--auto-tagging").returncode == 0
    machine.set_hardware(memory_kb=GIB_KB)

    result = install(machine, "--yes", "--replace")

    assert result.returncode == 0, result.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:latest-autotag", "AutoUpdate=registry"]  # not forced by itself
    told = "Auto tagging is not possible on this computer; the server tags nothing without --force-auto-tagging:\n"
    assert told + "  Memory: 1.0 GB, at least 2.0 GB\n" in result.stdout
    assert "not recommended" not in result.stdout
    assert "Tagging page" not in result.stdout


def test_a_forced_unit_stays_forced_and_is_not_refused(machine: Machine) -> None:
    machine.set_hardware(memory_kb=GIB_KB)
    assert install(machine, "--yes", "--force-auto-tagging").returncode == 0

    result = install(machine, "--yes", "--replace")

    assert result.returncode == 0, result.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:latest-autotag", "AutoUpdate=registry", FORCE_LINE]
    assert "tags nothing" not in result.stdout
    assert "Tagging page" in result.stdout


def test_switches_to_the_standard_edition_and_back(machine: Machine) -> None:
    machine.set_hardware(memory_kb=GIB_KB)
    assert install(machine, "--yes", "--force-auto-tagging", "--version", "0.3.3").returncode == 0

    standard = install(machine, "--yes", "--replace", "--no-auto-tagging", "--version", "0.3.3")
    assert standard.returncode == 0, standard.stderr
    assert image_lines(machine) == [f"Image={IMAGE}:0.3.3"]  # the force goes with the edition

    machine.set_hardware()
    assert install(machine, "--yes", "--replace", "--auto-tagging", "--version", "0.3.3").returncode == 0
    assert image_lines(machine) == [f"Image={IMAGE}:0.3.3-autotag"]


def test_the_minimum_exactly_is_enough(machine: Machine) -> None:
    machine.set_hardware(memory_kb=4 * GIB_KB, cores=4, free_kb=GIB_KB)

    result = install(machine, "--yes", "--auto-tagging")

    assert result.returncode == 0, result.stderr
    assert "not recommended" not in result.stdout


def test_2_gb_exactly_is_possible_but_not_recommended(machine: Machine) -> None:
    machine.set_hardware(memory_kb=2 * GIB_KB)

    result = install(machine, "--yes", "--auto-tagging")

    assert result.returncode == 0, result.stderr
    assert "  Memory: 2.0 GB of 4.0 GB\n" in result.stdout
    assert FORCE_LINE not in image_lines(machine)
