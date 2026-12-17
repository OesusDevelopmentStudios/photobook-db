# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from photobook_db.db import SettingsStore
from photobook_db.services.updates._fetch import FetchFailed, Release, fetch_latest_release
from photobook_db.services.updates._versions import parse_version, same_line
from photobook_db.utils.time import utc_now

UPDATE_CHECK_SETTING = "update_check"  # on unless an admin turns it off
LAST_CHECK_SETTING = "update_last_check"
CHECK_INTERVAL = timedelta(days=1)  # also after a failed check
FIRST_CHECK_DELAY_SECONDS = 60.0  # not while the server starts
WAKE_INTERVAL_SECONDS = 3600.0  # how often the thread looks whether a check is due

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LastCheck:
    checked_at: datetime
    latest_version: str | None  # as GitHub names it, e.g. "0.3.1"; None if the check failed
    url: str | None  # the release's page
    error: str | None  # why the check failed


@dataclass(frozen=True)
class AvailableUpdate:
    version: str
    same_line: bool  # False: a new 0.x line, which apps of this line cannot connect to
    url: str


class UpdateCheck:
    def __init__(
        self,
        settings: SettingsStore,
        current_version: str,
        fetch: Callable[[], Release] = fetch_latest_release,
    ) -> None:
        self._settings = settings
        self.current_version = current_version
        self._fetch = fetch
        self._checking = threading.Lock()  # the admin's check and the daily one take turns
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def enabled(self) -> bool:
        return self._settings.get(UPDATE_CHECK_SETTING) is not False

    def set_enabled(self, enabled: bool) -> None:
        """Turned on again, the thread checks within the hour if the last check is a day old."""
        self._settings.set(UPDATE_CHECK_SETTING, enabled)

    def last_check(self) -> LastCheck | None:
        stored = self._settings.get(LAST_CHECK_SETTING)
        if stored is None:
            return None

        return LastCheck(
            checked_at=datetime.fromisoformat(stored["checked_at"]),
            latest_version=stored.get("latest_version"),
            url=stored.get("url"),
            error=stored.get("error"),
        )

    def available_update(self) -> AvailableUpdate | None:
        """What newer_release() says, for the notices; None while the daily check is off."""
        return self.newer_release() if self.enabled() else None

    def newer_release(self) -> AvailableUpdate | None:
        """A release newer than this server, from the last check, also while the daily check is off."""
        last = self.last_check()
        if last is None or last.latest_version is None or last.url is None:
            return None

        latest = parse_version(last.latest_version)
        current = parse_version(self.current_version)
        if latest is None or current is None or latest <= current:
            return None

        return AvailableUpdate(last.latest_version, same_line(latest, current), last.url)

    def check_if_due(self) -> LastCheck | None:
        """Checks if it is on and the last check is a day old or older. None if no check was due."""
        last = self.last_check()
        if not self.enabled() or (last is not None and utc_now() - last.checked_at < CHECK_INTERVAL):
            return None

        return self.check_now()

    def check_now(self) -> LastCheck:
        """Also while the daily check is off. Keeps the outcome, a failure too."""
        with self._checking:
            return self._check()

    def _check(self) -> LastCheck:
        try:
            release = self._fetch()
            if parse_version(release.tag) is None:
                raise FetchFailed(f"GitHub's latest release {release.tag!r} has no version number.")

            last = LastCheck(utc_now(), release.tag.removeprefix("v"), release.url, None)
        except FetchFailed as failure:
            _logger.warning("Could not check for a new photobook-db version: %s", failure)
            last = LastCheck(utc_now(), None, None, str(failure))

        self._settings.set(LAST_CHECK_SETTING, {
            "checked_at": last.checked_at.isoformat(),
            "latest_version": last.latest_version,
            "url": last.url,
            "error": last.error,
        })
        return last

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="update-check", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)  # a check in progress may hold it up to its timeout; it is a daemon

    def _run(self) -> None:
        if self._stop.wait(FIRST_CHECK_DELAY_SECONDS):
            return

        while True:
            try:
                self.check_if_due()
            except Exception:
                _logger.exception("The update check failed; it runs again later")

            if self._stop.wait(WAKE_INTERVAL_SECONDS):
                return
