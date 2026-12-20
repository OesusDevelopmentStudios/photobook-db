# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tagger process with a model that needs no libraries: a picture's fingerprint is its file's content. Some contents
make it misbehave."""

import os
import sys
import time
from pathlib import Path

from photobook_db.services.auto_tagging._process import NORMAL_PRIORITY, run


class FakeModel:
    def __init__(self, name: str) -> None:
        self._name = name
        print("a library's chatter", flush=True)  # must not reach the server as an answer

    def fingerprint(self, path: Path) -> bytes:
        content = path.read_bytes()
        if content == b"no picture":
            raise ValueError(content)

        if content == b"crash":
            os._exit(9)

        if content == b"hang":
            time.sleep(60)

        if content == b"state":
            policy = os.sched_getscheduler(0) == os.SCHED_IDLE
            return f"{os.nice(0)} {policy} {os.environ['ORT_DISABLE_TELEMETRY']}".encode()

        return f"{self._name}:".encode() + content


if __name__ == "__main__":
    run(FakeModel, Path(sys.argv[1]), NORMAL_PRIORITY not in sys.argv)
