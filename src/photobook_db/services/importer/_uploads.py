# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime

from photobook_db.utils.time import utc_now


@dataclass(eq=False)  # each upload is itself, even when another looks the same
class UploadProgress:
    """What is known of an upload while it arrives and is stored, and after it failed."""

    user_id: int
    started_at: datetime
    file_name: str = ""  # from the file part's header; "" until it arrives or if it has none
    received_bytes: int = 0  # of the file
    storing: bool = False  # received: being checked and stored


class UploadsInProgress:
    """Kept in memory: the server is one process, and an upload ends with it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # uploads arrive on the event loop; the admin pages read from other threads
        self._uploads: list[UploadProgress] = []

    @contextmanager
    def track(self, user_id: int) -> Iterator[UploadProgress]:
        """Listed until the block ends, however it ends."""
        progress = UploadProgress(user_id, utc_now())
        with self._lock:
            self._uploads.append(progress)

        try:
            yield progress
        finally:
            with self._lock:
                self._uploads.remove(progress)

    def current(self) -> list[UploadProgress]:
        """Copies, oldest first: they no longer change while a page shows them."""
        with self._lock:
            return [replace(progress) for progress in self._uploads]
