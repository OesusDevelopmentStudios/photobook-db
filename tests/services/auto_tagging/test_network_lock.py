# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The lock cannot be undone, so each test tries it in a Python process of its own."""

import subprocess
import sys

import pytest

LOCK = "from photobook_db.services.auto_tagging._network_lock import refuse_network; refuse_network()\n"


def locked(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", LOCK + code], capture_output=True, text=True, check=False)


@pytest.mark.parametrize("family", ["AF_INET", "AF_INET6", "AF_UNIX"])
def test_no_socket_opens(family: str) -> None:
    result = locked(f"import socket; socket.socket(socket.{family})")

    assert result.stderr.strip().endswith("PermissionError: [Errno 13] Permission denied")


def test_it_holds_in_threads_and_child_processes() -> None:
    result = locked(
        "import socket, subprocess, sys, threading\n"
        "def attempt():\n"
        "    try: socket.socket(); print('opened')\n"
        "    except PermissionError: print('refused', flush=True)\n"
        "thread = threading.Thread(target=attempt); thread.start(); thread.join()\n"
        "subprocess.run([sys.executable, '-c', 'import socket; socket.socket()'], stderr=sys.stdout)\n"
    )

    assert result.stdout.startswith("refused\n")
    assert "PermissionError" in result.stdout


def test_no_way_around_through_io_uring() -> None:
    result = locked(
        "import ctypes\n"
        "library = ctypes.CDLL(None, use_errno=True)\n"
        "print(library.syscall(425, 4, ctypes.create_string_buffer(120)), ctypes.get_errno())"
    )

    assert result.stdout.split() == ["-1", "13"]


def test_files_and_pipes_still_work() -> None:
    result = locked("import subprocess; print(open('/proc/self/status').readline(), subprocess.check_output('true'))")

    assert (result.returncode, result.stderr) == (0, "")


# Also these in a process of their own: if the change did not hold, the lock would stay on the test's process.
REFUSED = (
    "\ntry:\n"
    "    _network_lock.refuse_network()\n"
    "except _network_lock.NetworkLockFailed as failure:\n"
    "    print(failure)\n"
    "import socket; socket.socket().close(); print('still opens sockets')\n"
)


def refused(change: str) -> str:
    """What refuse_network() says after the change, and that the process may still open sockets."""
    code = "from photobook_db.services.auto_tagging import _network_lock\n" + change + REFUSED
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert (result.returncode, result.stderr) == (0, "")
    return result.stdout


def test_an_unknown_processor_is_refused() -> None:
    said = refused("_network_lock.platform.machine = lambda: 'riscv64'")

    assert said == "no network lock for the processor riscv64\nstill opens sockets\n"


def test_a_lock_without_effect_is_noticed() -> None:
    said = refused("_network_lock._install = lambda program: None")

    assert said == "the kernel accepted the network lock but still opens sockets\nstill opens sockets\n"
