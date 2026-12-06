# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import math
import threading
from collections import deque
from datetime import datetime, timedelta

MAX_FAILED_ATTEMPTS = 10
ATTEMPT_WINDOW = timedelta(minutes=15)


class LoginAttempts:
    """Kept in memory: the server is one process, and a restart only resets the count. A try counts from its start,
    so tries at the same moment cannot pass the limit together; one that succeeds clears the count."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tries: dict[str, deque[datetime]] = {}
        self._size_after_sweep = 0

    def start(self, username: str, now: datetime) -> int | None:
        """Counts a try: None if it may go ahead. Otherwise it is not counted, and this is how long until the oldest
        counted try expires."""
        with self._lock:
            self._forget_old_names(now)
            tries = self._tries.setdefault(username, deque())
            while tries and now - tries[0] >= ATTEMPT_WINDOW:
                tries.popleft()

            if len(tries) >= MAX_FAILED_ATTEMPTS:
                return math.ceil((tries[0] + ATTEMPT_WINDOW - now).total_seconds())

            tries.append(now)
            return None

    def succeeded(self, username: str) -> None:
        with self._lock:
            self._tries.pop(username, None)

    def _forget_old_names(self, now: datetime) -> None:
        """Names tried with a wrong password would pile up; swept once there are twice as many as after the last
        sweep, so a try costs the same however many there are."""
        if len(self._tries) < 2 * self._size_after_sweep + 100:
            return

        self._tries = {name: tries for name, tries in self._tries.items() if tries and now - tries[-1] < ATTEMPT_WINDOW}
        self._size_after_sweep = len(self._tries)
