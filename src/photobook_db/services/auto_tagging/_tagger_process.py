# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import json
import os
import selectors
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from photobook_db.services.auto_tagging._fingerprints import Picture
from photobook_db.services.auto_tagging._learning_requests import ApplyRequest, ApplyResult, LearnRequest, LearnResult
from photobook_db.services.auto_tagging._process import NORMAL_PRIORITY

START_TIMEOUT_SECONDS = 60.0
PICTURE_TIMEOUT_SECONDS = 120.0  # also for loading the model, on a slow computer under load
LEARN_TIMEOUT_SECONDS = 3600.0  # 20,000 items and 30 tags took 39 s with one core
DUPLICATES_TIMEOUT_SECONDS = 3600.0  # 100,000 pictures took 36 s with two cores
IDLE_LIFETIME_SECONDS = 60.0
_READ_BYTES = 65536


class TaggerFailed(Exception):
    """The message says why, for the log and the admin. The next request starts the process again."""


def tagger_command(
    models_folder: Path, fingerprints_file: Path, cores: int, normal_priority: bool = False
) -> list[str]:
    """normal_priority: for the hardware check."""
    # -I: only installed code, whatever folder the server was started in
    module = "photobook_db.services.auto_tagging._process"
    command = [sys.executable, "-I", "-m", module, str(models_folder), str(fingerprints_file), str(cores)]
    return [*command, NORMAL_PRIORITY] if normal_priority else command


class TaggerProcess:
    """Starts the tagger process when there is something to do. One thread makes the requests; any may stop it."""

    def __init__(self, command: list[str], clock: Callable[[], float] = time.monotonic) -> None:
        self._command = command
        self._clock = clock
        self._process: subprocess.Popen[bytes] | None = None
        self._unread = b""
        self._last_used = 0.0
        self._stopped = False
        self._requesting = threading.Lock()  # held during a request; stop() does not wait for it to kill the process
        self._starting = threading.Lock()  # between starting a process and stopping for good

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def fingerprint(self, model: str, pictures: list[tuple[Picture, Path]]) -> set[str]:
        """Makes and saves the fingerprints of these pictures, each with its file. Gives the SHA-256 of those that could
        not be read. Raises TaggerFailed, and then none of them is saved."""
        request = {
            "do": "fingerprint",
            "model": model,
            "pictures": [
                {"sha256": picture.sha256, "revision": picture.revision, "path": str(path)}
                for picture, path in pictures
            ],
        }
        return set(self._ask(request, PICTURE_TIMEOUT_SECONDS * (1 + len(pictures)))["failed"])

    def learn(self, request: LearnRequest) -> LearnResult:
        """Raises TaggerFailed."""
        return LearnResult.from_json(self._ask(request.to_json(), LEARN_TIMEOUT_SECONDS))

    def apply(self, request: ApplyRequest) -> ApplyResult:
        """Raises TaggerFailed."""
        return ApplyResult.from_json(self._ask(request.to_json(), PICTURE_TIMEOUT_SECONDS))

    def find_duplicates(self) -> int:
        """Compares all fingerprints and saves the pairs that are nearly the same; gives how many. Raises
        TaggerFailed."""
        return self._ask({"do": "find duplicates"}, DUPLICATES_TIMEOUT_SECONDS)["found"]

    def end_if_idle(self) -> None:
        """Gives its memory back after IDLE_LIFETIME_SECONDS without a request."""
        with self._requesting:
            if self._process is not None and self._clock() - self._last_used >= IDLE_LIFETIME_SECONDS:
                self._end(self._process)

    def stop(self) -> None:
        """For good, at once, also in the middle of a request: what it had not answered is done again another time."""
        with self._starting:
            self._stopped = True
            process = self._process  # once: the requesting thread may let go of one that ended by itself
            if process is not None:
                process.kill()

        with self._requesting:  # a request in progress fails now
            if self._process is not None:
                self._end(self._process)

    def _ask(self, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        with self._requesting:
            process = self._started()
            assert process.stdin is not None
            try:
                process.stdin.write(json.dumps(request).encode() + b"\n")
                process.stdin.flush()
                return self._answer(process, timeout)
            except BrokenPipeError:
                raise self._failed(process) from None
            finally:
                self._last_used = self._clock()

    def _started(self) -> subprocess.Popen[bytes]:
        with self._starting:
            if self._stopped:
                raise TaggerFailed("The tagger is stopped")

            if self._process is not None:
                return self._process

            self._unread = b""
            process = self._process = subprocess.Popen(
                self._command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env=os.environ | {"ORT_DISABLE_TELEMETRY": "1"},  # onnxruntime would report its use to Microsoft
                start_new_session=True,  # Ctrl+C in a terminal is for the server, which stops it
            )

        answer = self._answer(process, START_TIMEOUT_SECONDS)
        if not answer.get("ready"):
            self._end(process)
            raise TaggerFailed(answer.get("refused", "The tagger process did not start"))

        return process

    def _answer(self, process: subprocess.Popen[bytes], timeout: float) -> dict[str, Any]:
        assert process.stdout is not None
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while b"\n" not in self._unread:
                if not selector.select(max(0.0, deadline - time.monotonic())):
                    raise self._failed(process, f"gave no answer within {timeout:.0f} seconds")

                received = os.read(process.stdout.fileno(), _READ_BYTES)
                if not received:
                    raise self._failed(process)

                self._unread += received

        line, _, self._unread = self._unread.partition(b"\n")
        return json.loads(line)

    def _failed(self, process: subprocess.Popen[bytes], what: str | None = None) -> TaggerFailed:
        """Without `what`, the process has ended by itself, or stop() killed it."""
        if what is not None:
            process.kill()

        self._end(process)
        if self._stopped:
            return TaggerFailed("The tagger is stopped")

        return TaggerFailed(f"The tagger process {what or f'ended with code {process.returncode}'}")

    def _end(self, process: subprocess.Popen[bytes]) -> None:
        """It ends by itself when its stdin does; one that does not is killed."""
        assert process.stdin is not None and process.stdout is not None
        try:
            process.stdin.close()
        except BrokenPipeError:
            pass

        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

        process.stdout.close()
        self._process = None
