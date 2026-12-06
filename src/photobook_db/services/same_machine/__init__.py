# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The client sends HMAC-SHA256 of "photobook-db" keyed with the machine ID, so the ID never leaves the
computer. Its address is not used: behind a proxy or Podman's port forwarding it can look local or remote."""

import hashlib
import hmac
from pathlib import Path

from photobook_db.utils.problems import Problem

_APP_SPECIFIC_MESSAGE = b"photobook-db"


def app_specific_id(machine_id: str) -> str:
    return hmac.new(machine_id.strip().encode(), _APP_SPECIFIC_MESSAGE, hashlib.sha256).hexdigest()


class SameMachine:
    def __init__(self, machine_id_file: Path, host_library_dir: Path) -> None:
        """machine_id_file is read once; if it cannot be read, no client is on the same machine."""
        self._expected_id = _expected_id(machine_id_file)
        self._host_library_dir = host_library_dir

    def library_dir_for(self, client_id: str) -> Path:
        """Raises 404 not_same_machine unless the client sent this computer's ID."""
        sent = client_id.strip().lower().encode()  # bytes: compare_digest refuses non-ASCII text
        if self._expected_id is None or not hmac.compare_digest(self._expected_id.encode(), sent):
            raise Problem(
                404,
                "not_same_machine",
                "Not on the same computer",
                "The library folder is only given to a client on the computer the server runs on.",
            )

        return self._host_library_dir


def _expected_id(machine_id_file: Path) -> str | None:
    try:
        machine_id = machine_id_file.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None

    return app_specific_id(machine_id) if machine_id else None


__all__ = ["SameMachine", "app_specific_id"]
