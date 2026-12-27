# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import http.client
import io
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import timedelta

import pytest

from photobook_db.db import Database, SettingsStore
from photobook_db.services.updates import (
    UPDATE_CHECK_SETTING,
    AvailableUpdate,
    FetchFailed,
    Release,
    UpdateCheck,
    fetch_latest_release,
    parse_version,
    same_line,
)
from photobook_db.utils.time import utc_now

RELEASE_URL = "https://github.com/OesusDevelopmentStudios/photobook-db/releases/tag/v0.3.1"


class FakeGitHub:
    """Answers with a release, or fails; counts the questions."""

    def __init__(self, tag: str = "v0.3.2") -> None:
        self.tag = tag
        self.failure: str | None = None
        self.asked = 0

    def __call__(self) -> Release:
        self.asked += 1
        if self.failure is not None:
            raise FetchFailed(self.failure)

        return Release(self.tag, RELEASE_URL)


@pytest.fixture
def settings(database: Database) -> SettingsStore:
    return SettingsStore(database)


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()


def checker(settings: SettingsStore, github: FakeGitHub, current: str = "0.3.1") -> UpdateCheck:
    return UpdateCheck(settings, current, github)


@pytest.mark.parametrize(
    ("text", "version"),
    [("0.3.1", (0, 3, 1, 1)), ("v1.12.0", (1, 12, 0, 1)), ("0.3.1.dev0", (0, 3, 1, 0)), ("0.4.0rc1", (0, 4, 0, 0)),
     ("latest", None), ("0.3", None), ("", None)],
)
def test_reads_versions(text: str, version: tuple[int, ...] | None) -> None:
    assert parse_version(text) == version


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [("0.3.1", "0.3.5", True), ("0.3.2", "0.4.0", False), ("1.0.0", "1.4.2", True), ("1.4.0", "2.0.0", False),
     ("0.9.0", "1.0.0", False)],
)
def test_a_line_is_a_0x_or_a_major_version(first: str, second: str, same: bool) -> None:
    first_version, second_version = parse_version(first), parse_version(second)
    assert first_version is not None and second_version is not None
    assert same_line(first_version, second_version) is same


@pytest.mark.parametrize(
    ("current", "latest", "update"),
    [
        ("0.3.1", "v0.3.2", AvailableUpdate("0.3.2", True, RELEASE_URL)),
        ("0.3.1", "v0.4.0", AvailableUpdate("0.4.0", False, RELEASE_URL)),
        ("0.3.1.dev0", "v0.3.1", AvailableUpdate("0.3.1", True, RELEASE_URL)),  # a build before the release
        ("0.3.1", "v0.3.1", None),
        ("0.3.1", "v0.3.1", None),
        ("0.4.0.dev0", "v0.3.2", None),
    ],
)
def test_says_whether_the_latest_release_is_newer(
    settings: SettingsStore, current: str, latest: str, update: AvailableUpdate | None
) -> None:
    updates = checker(settings, FakeGitHub(latest), current)

    updates.check_now()

    assert updates.available_update() == update


def test_nothing_is_known_before_the_first_check(settings: SettingsStore, github: FakeGitHub) -> None:
    updates = checker(settings, github)

    assert (updates.last_check(), updates.available_update()) == (None, None)


def test_checks_once_a_day(settings: SettingsStore, github: FakeGitHub) -> None:
    updates = checker(settings, github)

    assert updates.check_if_due() is not None
    assert updates.check_if_due() is None  # checked just now
    age(settings, timedelta(hours=23))
    assert updates.check_if_due() is None
    age(settings, timedelta(days=1))
    assert updates.check_if_due() is not None
    assert github.asked == 2


def test_a_failed_check_is_kept_and_tried_again_the_next_day(settings: SettingsStore, github: FakeGitHub) -> None:
    updates = checker(settings, github)
    github.failure = "GitHub could not be reached: timed out"

    updates.check_if_due()

    last = updates.last_check()
    assert last is not None
    assert (last.latest_version, last.error) == (None, "GitHub could not be reached: timed out")
    assert updates.available_update() is None
    assert updates.check_if_due() is None
    age(settings, timedelta(days=1))
    github.failure = None
    assert updates.check_if_due() is not None
    assert updates.available_update() == AvailableUpdate("0.3.2", True, RELEASE_URL)


def test_a_release_without_a_version_is_a_failed_check(settings: SettingsStore) -> None:
    updates = checker(settings, FakeGitHub("latest-and-greatest"))

    last = updates.check_now()

    assert last.error == "GitHub's latest release 'latest-and-greatest' has no version number."
    assert updates.available_update() is None


def test_turned_off_it_asks_nothing_and_shows_nothing(settings: SettingsStore, github: FakeGitHub) -> None:
    updates = checker(settings, github)
    updates.check_now()
    settings.set(UPDATE_CHECK_SETTING, False)
    age(settings, timedelta(days=2))

    assert updates.check_if_due() is None
    assert github.asked == 1
    assert updates.available_update() is None  # no notice of the earlier answer either
    assert updates.newer_release() == AvailableUpdate("0.3.2", True, RELEASE_URL)  # for the Updates page
    settings.set(UPDATE_CHECK_SETTING, True)
    assert updates.available_update() is not None


def test_two_checks_at_once_ask_one_after_the_other(settings: SettingsStore) -> None:
    asking = threading.Lock()
    overlapped: list[bool] = []

    def fetch() -> Release:
        free = asking.acquire(blocking=False)
        overlapped.append(not free)
        time.sleep(0.1)
        if free:
            asking.release()

        return Release("v0.3.2", RELEASE_URL)

    updates = UpdateCheck(settings, "0.3.1", fetch)
    threads = [threading.Thread(target=updates.check_now) for _ in range(2)]
    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    assert overlapped == [False, False]


def test_the_thread_checks_a_while_after_the_start(
    settings: SettingsStore, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("photobook_db.services.updates._service.FIRST_CHECK_DELAY_SECONDS", 0.2)
    updates = checker(settings, github)

    updates.start()
    assert github.asked == 0  # not at once
    deadline = time.monotonic() + 5
    while github.asked == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    started_stopping = time.monotonic()
    updates.stop()

    assert github.asked == 1
    assert time.monotonic() - started_stopping < 1  # it does not wait out the hour


def test_stopping_before_the_first_check_asks_nothing(settings: SettingsStore, github: FakeGitHub) -> None:
    updates = checker(settings, github)

    updates.start()
    updates.stop()

    assert github.asked == 0


def age(settings: SettingsStore, by: timedelta) -> None:
    """Moves the last check back in time."""
    stored = settings.get("update_last_check")
    stored["checked_at"] = (utc_now() - by).isoformat()
    settings.set("update_last_check", stored)


class FakeAnswer(io.BytesIO):
    def __enter__(self) -> "FakeAnswer":
        return self

    def __exit__(self, *_details: object) -> None:
        self.close()


def answer_with(monkeypatch: pytest.MonkeyPatch, body: bytes | Exception) -> list[urllib.request.Request]:
    """GitHub's answer to every request, which are kept."""
    requests: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> FakeAnswer:
        requests.append(request)
        if isinstance(body, Exception):
            raise body

        return FakeAnswer(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return requests


def test_fetches_the_latest_release(monkeypatch: pytest.MonkeyPatch) -> None:
    requests = answer_with(monkeypatch, json.dumps({"tag_name": "v0.3.1", "html_url": RELEASE_URL}).encode())

    assert fetch_latest_release() == Release("v0.3.1", RELEASE_URL)
    [request] = requests
    assert request.full_url == "https://api.github.com/repos/OesusDevelopmentStudios/photobook-db/releases/latest"
    assert request.get_header("User-agent").startswith("photobook-db/")


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (urllib.error.URLError("timed out"), "GitHub could not be reached: <urlopen error timed out>"),
        (urllib.error.HTTPError("https://api.github.com", 404, "Not Found", {}, None),  # type: ignore[arg-type]
         "GitHub could not be reached: HTTP Error 404: Not Found"),
        (b"<html>", "GitHub's answer was not readable."),
        (http.client.BadStatusLine("nonsense"), "GitHub's answer was not readable."),
        (http.client.IncompleteRead(b"{"), "GitHub's answer was not readable."),
        (b'{"message": "rate limited"}', "GitHub's answer named no release."),
        (json.dumps({"tag_name": "v0.3.1", "html_url": "https://elsewhere.example/v0.3.1"}).encode(),
         "GitHub's answer named no release."),
    ],
    ids=["unreachable", "no release", "not JSON", "not HTTP", "cut off", "no tag", "a link elsewhere"],
)
def test_a_failed_fetch_says_why(monkeypatch: pytest.MonkeyPatch, answer: bytes | Exception, message: str) -> None:
    answer_with(monkeypatch, answer)

    with pytest.raises(FetchFailed) as failure:
        fetch_latest_release()

    assert str(failure.value) == message
