# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""TaggerProcess with the real process and a fake model (fake_tagger.py)."""

import io
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from photobook_db.services.auto_tagging import Fingerprints, TaggerProcess, tagger_command
from photobook_db.services.auto_tagging import _process, _tagger_process
from photobook_db.services.auto_tagging._fingerprints import DuplicatePair, Picture
from photobook_db.services.auto_tagging._process import NORMAL_PRIORITY
from photobook_db.services.auto_tagging._tagger_process import TaggerFailed

from ...helpers import wait_until

FAKE_TAGGER = Path(__file__).with_name("fake_tagger.py")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Pictures:
    """Files with the given contents, each as a picture of its own."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def of(self, *contents: str) -> list[tuple[Picture, Path]]:
        pictures = []
        for content in contents:
            path = self._folder / f"{content}.webp"
            path.write_text(content)
            pictures.append((Picture(content.encode().hex().ljust(64, "0"), 0), path))

        return pictures


@pytest.fixture
def pictures(tmp_path: Path) -> Pictures:
    return Pictures(tmp_path)


@pytest.fixture
def fingerprints(tmp_path: Path) -> Fingerprints:
    prepared = Fingerprints(tmp_path / "autotag.sqlite3")
    prepared.prepare()
    return prepared


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def tagger(tmp_path: Path, fingerprints: Fingerprints, clock: Clock) -> Iterator[TaggerProcess]:
    started = TaggerProcess([sys.executable, str(FAKE_TAGGER), str(tmp_path / "autotag.sqlite3")], clock)
    yield started
    started.stop()


def test_saves_the_fingerprints(tagger: TaggerProcess, fingerprints: Fingerprints, pictures: Pictures) -> None:
    house, tree = pictures.of("house", "tree")
    assert not tagger.running  # nothing to do yet

    assert tagger.fingerprint("drawings", [house, tree]) == set()
    assert tagger.fingerprint("photos", [tree]) == set()

    assert fingerprints.vectors("drawings-1", [house[0], tree[0]]) == {
        house[0]: b"drawings:house", tree[0]: b"drawings:tree"
    }
    assert fingerprints.vectors("photos-1", [house[0], tree[0]]) == {tree[0]: b"photos:tree"}


def test_finds_duplicates_in_the_process(tagger: TaggerProcess, fingerprints: Fingerprints) -> None:
    one, other = b"\x00\x3c\x00\x00", b"\x00\x00\x00\x3c"  # (1, 0) and (0, 1), as 16-bit numbers
    house, copy, tree = (Picture(digit * 64, 0) for digit in "123")
    fingerprints.save("drawings-1", [(house, one), (copy, one), (tree, other)])

    assert tagger.find_duplicates() == 1

    assert fingerprints.duplicates() == [DuplicatePair(house.sha256, copy.sha256, 1.0)]


def test_an_unreadable_picture_does_not_stop_the_others(
    tagger: TaggerProcess, fingerprints: Fingerprints, pictures: Pictures, tmp_path: Path
) -> None:
    house, broken = pictures.of("house", "no picture")
    gone = (Picture("c3" * 32, 0), tmp_path / "gone.webp")

    assert tagger.fingerprint("drawings", [broken, gone, house]) == {broken[0].sha256, gone[0].sha256}

    assert fingerprints.missing("drawings-1", [broken[0], gone[0], house[0]]) == [broken[0], gone[0]]


def test_it_gives_way_to_everything_else_and_reports_nothing(
    tagger: TaggerProcess, fingerprints: Fingerprints, pictures: Pictures
) -> None:
    [state] = pictures.of("state")

    tagger.fingerprint("drawings", [state])

    assert fingerprints.vectors("drawings-1", [state[0]]) == {state[0]: b"19 True 1"}


def test_for_the_hardware_check_it_keeps_the_normal_priority(
    tmp_path: Path, fingerprints: Fingerprints, pictures: Pictures
) -> None:
    tagger = TaggerProcess([sys.executable, str(FAKE_TAGGER), str(tmp_path / "autotag.sqlite3"), NORMAL_PRIORITY])
    [state] = pictures.of("state")

    try:
        tagger.fingerprint("drawings", [state])
    finally:
        tagger.stop()

    assert fingerprints.vectors("drawings-1", [state[0]]) == {state[0]: f"{os.nice(0)} False 1".encode()}


def test_it_says_it_is_ready_before_it_gives_way(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """So that a busy computer cannot make its start time out. Run here, in the test's own process."""
    done: list[object] = []
    monkeypatch.setattr(_process, "_answers_only", lambda: None)
    monkeypatch.setattr(_process, "refuse_network", lambda: None)  # never in the test's own process
    monkeypatch.setattr(_process, "_write", lambda _answers, answer: done.append(answer))
    monkeypatch.setattr(_process, "_run_behind_everything_else", lambda: done.append("gives way"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    _process.run(lambda _name: None, tmp_path / "autotag.sqlite3")

    assert done == [{"ready": True}, "gives way"]


@pytest.mark.parametrize("options, lowest", [([], True), ([NORMAL_PRIORITY], False)])
def test_the_command_line_chooses_the_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: list[str], lowest: bool
) -> None:
    started: list[bool] = []
    monkeypatch.setattr(_process, "run", lambda _load, _file, lowest_priority: started.append(lowest_priority))
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")  # main() sets it: put back afterwards

    _process.main([str(tmp_path / "models"), str(tmp_path / "autotag.sqlite3"), "1", *options])

    assert started == [lowest]


def test_it_ends_when_idle_and_starts_again(tagger: TaggerProcess, pictures: Pictures, clock: Clock) -> None:
    tagger.fingerprint("drawings", pictures.of("house"))
    clock.now += 59
    tagger.end_if_idle()
    assert tagger.running

    clock.now += 1
    tagger.end_if_idle()

    assert not tagger.running
    assert tagger.fingerprint("drawings", pictures.of("tree")) == set()


def test_a_crash_is_reported_and_the_next_request_works(
    tagger: TaggerProcess, fingerprints: Fingerprints, pictures: Pictures
) -> None:
    house, crash = pictures.of("house", "crash")

    with pytest.raises(TaggerFailed, match="ended with code 9"):
        tagger.fingerprint("drawings", [house, crash])

    assert not tagger.running
    assert fingerprints.missing("drawings-1", [house[0]]) == [house[0]]  # a request is saved as a whole
    assert tagger.fingerprint("drawings", [house]) == set()


def test_one_that_hangs_is_ended(
    tagger: TaggerProcess, pictures: Pictures, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_tagger_process, "PICTURE_TIMEOUT_SECONDS", 0.1)

    with pytest.raises(TaggerFailed, match="gave no answer within 0 seconds"):  # 0.1 for the request, 0.1 a picture
        tagger.fingerprint("drawings", pictures.of("hang"))

    assert not tagger.running


def test_stopping_the_server_does_not_wait_for_a_picture(tmp_path: Path, pictures: Pictures) -> None:
    """At normal priority: at the lowest, a busy computer gives the killed process no time to end."""
    tagger = TaggerProcess(
        [sys.executable, str(FAKE_TAGGER), str(tmp_path / "autotag.sqlite3"), NORMAL_PRIORITY]
    )
    failures: list[str] = []

    def work() -> None:
        try:
            tagger.fingerprint("drawings", pictures.of("hang"))
        except TaggerFailed as failure:
            failures.append(str(failure))

    worker = threading.Thread(target=work, daemon=True)  # so that a stop that waits fails, not hangs
    worker.start()
    wait_until(lambda: tagger.running, 60, "tagger process")

    time.sleep(0.3)  # in the middle of the picture
    started_at = time.monotonic()
    tagger.stop()
    worker.join(60)

    assert not worker.is_alive()
    assert time.monotonic() - started_at < 30  # the picture takes 60
    assert failures == ["The tagger is stopped"]
    assert not tagger.running
    with pytest.raises(TaggerFailed, match="stopped"):  # and it stays so
        tagger.fingerprint("drawings", pictures.of("house"))


# The tagger process on a processor it has no network lock for; a model it loads leaves a file named model-loaded
UNLOCKED = (
    "import sys; from pathlib import Path\n"
    "from photobook_db.services.auto_tagging import _network_lock, _process\n"
    "_network_lock.platform.machine = lambda: 'riscv64'\n"
    "_process.run(lambda name: Path(sys.argv[1]).with_name('model-loaded').touch(), Path(sys.argv[1]))"
)


def test_it_does_not_run_without_the_network_lock(tmp_path: Path, pictures: Pictures) -> None:
    tagger = TaggerProcess([sys.executable, "-c", UNLOCKED, str(tmp_path / "autotag.sqlite3")])

    with pytest.raises(TaggerFailed, match="does not run without its network lock: no network lock for the .* riscv64"):
        tagger.fingerprint("drawings", pictures.of("house"))

    assert not tagger.running
    assert not (tmp_path / "model-loaded").exists()


def test_stopping_while_the_process_ends_by_itself(tmp_path: Path) -> None:
    """The requesting thread lets go of a process that ended just while stop() looks at it."""
    killed: list[bool] = []

    class Ended:
        def kill(self) -> None:
            killed.append(True)

    class Vanishing(TaggerProcess):
        looks = 0

        @property
        def _process(self) -> Ended | None:
            self.looks += 1
            return Ended() if self.looks == 1 else None

        @_process.setter
        def _process(self, _value: object) -> None:
            pass

    Vanishing([sys.executable, str(FAKE_TAGGER), str(tmp_path / "autotag.sqlite3")]).stop()

    assert killed == [True]


def test_the_command_runs_the_installed_process(tmp_path: Path, fingerprints: Fingerprints) -> None:
    """Without models it starts, locks itself, and fails only once it needs one. At normal priority: at the lowest, a
    busy computer may give it no time to end, and it is killed."""
    tagger = TaggerProcess(
        tagger_command(tmp_path / "no-models", tmp_path / "autotag.sqlite3", cores=1, normal_priority=True)
    )

    with pytest.raises(TaggerFailed, match="ended with code 1"):
        tagger.fingerprint("drawings", [(Picture("a1" * 32, 0), tmp_path / "house.webp")])
