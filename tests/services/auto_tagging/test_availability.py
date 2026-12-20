# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The hardware check: what the computer has, a few timed pictures, and one of three results."""

import logging
import os
import platform
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from photobook_db.db import Database
from photobook_db.services.auto_tagging import (
    AutoTaggingSettings,
    HardwareCheck,
    StartupCheck,
    Suitability,
    TaggerProcess,
    tagger_command,
    this_machine,
)
from photobook_db.services.auto_tagging._availability import GIB, Machine, check_hardware, judged, timed
from photobook_db.services.auto_tagging._tagger_process import TaggerFailed

from ...helpers import raised_problem, wait_until
from ..media.origins_library import Library

GOOD = Machine("x86_64", has_instructions=True, cores=4, memory=4 * GIB, free_disk=1 * GIB)  # the minimum exactly
FAST = {"drawings": 5.0, "photos": 0.1}


class Instant:
    """In place of the tagger process, which test_tagger_process.py tries: reads every picture at once, so that a busy
    computer cannot make the check's result another. Keeps its fingerprints file."""

    def __init__(self, fingerprints_file: Path) -> None:
        self.fingerprints_file = fingerprints_file
        self.prepared = fingerprints_file.exists()
        self.stopped = False

    def fingerprint(self, model: str, pictures: list) -> set[str]:
        return set()

    def stop(self) -> None:
        self.stopped = True


def wait_for(check: StartupCheck) -> HardwareCheck:
    wait_until(lambda: check.result() is not None, 60, "result of the check")
    result = check.result()
    assert result is not None
    return result


# The three results


def test_the_minimum_and_a_picture_in_5_seconds_are_suitable() -> None:
    assert judged(GOOD, FAST, None) == HardwareCheck(Suitability.SUITABLE, GOOD, FAST, [])


@pytest.mark.parametrize(
    ("change", "seconds", "shortfall"),
    [
        ({"has_instructions": False}, FAST, "Processor: no AVX2"),
        ({"architecture": "aarch64", "has_instructions": False}, FAST, "Processor: no ASIMDDP"),
        ({"architecture": "riscv64", "has_instructions": False}, FAST, "Processor: riscv64"),
        ({"cores": 3}, FAST, "Cores: 3 of 4"),
        ({"memory": 3 * GIB}, FAST, "Memory: 3.0 GB of 4.0 GB"),
        ({"free_disk": GIB // 2}, FAST, "Free disk space: 0.5 GB of 1.0 GB"),
        ({}, {"drawings": 5.1, "photos": 0.1}, "Drawings model: 5.1 s per picture, at most 5 s"),
        ({}, {"drawings": 1.0, "photos": 6.0}, "Photos model: 6.0 s per picture, at most 5 s"),
    ],
)
def test_anything_missed_is_not_recommended_and_says_what(
    change: dict, seconds: dict[str, float], shortfall: str
) -> None:
    check = judged(replace(GOOD, **change), seconds, None)

    assert (check.suitability, check.shortfalls) == (Suitability.NOT_RECOMMENDED, [shortfall])


def test_every_shortfall_is_listed() -> None:
    check = judged(replace(GOOD, cores=2, memory=3 * GIB), FAST, None)

    assert check.shortfalls == ["Cores: 2 of 4", "Memory: 3.0 GB of 4.0 GB"]


def test_models_that_do_not_load_are_not_possible() -> None:
    check = judged(GOOD, {}, "illegal instruction")

    assert (check.suitability, check.shortfalls) == (
        Suitability.NOT_POSSIBLE, ["The picture models do not load: illegal instruction"]
    )


@pytest.mark.parametrize(("memory", "suitability"), [(2 * GIB - 1, "not_possible"), (2 * GIB, "not_recommended")])
def test_under_2_gb_memory_is_not_possible(memory: int, suitability: str) -> None:
    assert judged(replace(GOOD, memory=memory), FAST, None).suitability == suitability


def test_forced_under_2_gb_memory_is_only_not_recommended() -> None:
    """install.sh --force-auto-tagging: the admin may turn it on and see how it goes."""
    check = judged(replace(GOOD, memory=GIB, cores=2), FAST, None, forced=True)

    assert (check.suitability, check.shortfalls) == (
        Suitability.NOT_RECOMMENDED, ["Cores: 2 of 4", "Memory: 1.0 GB, at least 2.0 GB"]
    )
    assert check.seconds_per_picture == FAST


def test_forced_models_that_do_not_load_stay_not_possible() -> None:
    assert judged(replace(GOOD, memory=GIB), {}, "out of memory", forced=True).suitability == Suitability.NOT_POSSIBLE


# What the computer has


def fake_root(tmp_path: Path, flags: str = "", cgroup: str = "", limits: dict[str, str] | None = None) -> Path:
    """/proc and /sys as a test needs them; limits: file under /sys/fs/cgroup → content."""
    (tmp_path / "proc/self").mkdir(parents=True)
    (tmp_path / "proc/cpuinfo").write_text(f"processor\t: 0\nflags\t\t: {flags}\nFeatures\t: {flags}\n")
    (tmp_path / "proc/meminfo").write_text("MemTotal:       8388608 kB\nMemFree:  1024 kB\n")
    (tmp_path / "proc/self/cgroup").write_text(f"0::{cgroup}\n")
    for name, content in (limits or {}).items():
        path = tmp_path / "sys/fs/cgroup" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    return tmp_path


@pytest.fixture
def wanted_instruction() -> str:
    instructions = {"x86_64": "avx2", "aarch64": "asimddp"}
    if platform.machine() not in instructions:
        pytest.skip("only on Intel, AMD and ARM computers")

    return instructions[platform.machine()]


@pytest.mark.parametrize("present", [True, False])
def test_finds_the_processors_instructions(tmp_path: Path, wanted_instruction: str, present: bool) -> None:
    flags = f"fpu sse4_2 {wanted_instruction if present else ''} fma"

    assert this_machine(tmp_path, fake_root(tmp_path, flags)).has_instructions is present


def test_the_memory_is_the_computers_without_a_limit(tmp_path: Path) -> None:
    root = fake_root(tmp_path, cgroup="/system.slice/photobook.service", limits={"memory.max": "max"})

    assert this_machine(tmp_path, root).memory == 8 * GIB


@pytest.mark.parametrize(
    "limits",
    [
        {"system.slice/photobook.service/memory.max": str(3 * GIB)},  # its own
        {"system.slice/memory.max": str(3 * GIB), "system.slice/photobook.service/memory.max": "max"},  # above it
        {"memory/memory.limit_in_bytes": str(3 * GIB)},  # cgroup v1
    ],
)
def test_a_lower_limit_of_the_service_or_the_container_counts(tmp_path: Path, limits: dict[str, str]) -> None:
    root = fake_root(tmp_path, cgroup="/system.slice/photobook.service", limits=limits)

    assert this_machine(tmp_path, root).memory == 3 * GIB


def test_a_cpu_quota_limits_the_cores(tmp_path: Path) -> None:
    unlimited = this_machine(tmp_path / "a", fake_root(tmp_path / "a", limits={"cpu.max": "max 100000"}))
    limited = this_machine(tmp_path / "b", fake_root(tmp_path / "b", limits={"cpu.max": "150000 100000"}))

    assert unlimited.cores == len(os.sched_getaffinity(0))
    assert limited.cores == min(2, unlimited.cores)


# Timing the pictures


class Stopwatch:
    """In place of the tagger process: loading a model takes 10 s, each picture 1 s; it may fail to read them."""

    def __init__(self, reads: bool = True) -> None:
        self.now = 0.0
        self._loaded: set[str] = set()
        self._reads = reads

    def fingerprint(self, model: str, pictures: list) -> set[str]:
        if model not in self._loaded:
            self._loaded.add(model)
            self.now += 10

        self.now += len(pictures)
        return set() if self._reads else {pictures[0][0].sha256}


def test_times_each_model_after_loading_it(tmp_path: Path) -> None:
    stopwatch = Stopwatch()

    assert timed(stopwatch, tmp_path, clock=lambda: stopwatch.now) == {"drawings": 1.0, "photos": 1.0}


def test_a_picture_the_model_cannot_read_fails_the_check(tmp_path: Path) -> None:
    with pytest.raises(TaggerFailed):
        timed(Stopwatch(reads=False), tmp_path)


def test_the_check_uses_a_fingerprints_file_of_its_own() -> None:
    taggers: list[Instant] = []

    def start(fingerprints_file: Path) -> Instant:
        taggers.append(Instant(fingerprints_file))
        return taggers[-1]

    check = check_hardware(GOOD, start)

    assert check.suitability == Suitability.SUITABLE
    assert set(check.seconds_per_picture) == {"drawings", "photos"}
    [tagger] = taggers
    assert tagger.prepared and tagger.stopped
    assert not tagger.fingerprints_file.exists()  # gone with its temporary folder


def test_models_that_cannot_be_loaded_make_it_not_possible(tmp_path: Path) -> None:
    check = check_hardware(GOOD, lambda file: TaggerProcess(tagger_command(tmp_path / "no-models", file, cores=1)))

    assert check.suitability == Suitability.NOT_POSSIBLE
    assert check.shortfalls[0].startswith("The picture models do not load: ")


def test_with_too_little_memory_no_model_is_loaded() -> None:
    def start(_file: Path) -> TaggerProcess:
        raise AssertionError("no tagger")

    assert check_hardware(replace(GOOD, memory=GIB), start).suitability == Suitability.NOT_POSSIBLE


def test_forced_with_too_little_memory_the_models_are_timed() -> None:
    check = check_hardware(replace(GOOD, memory=GIB), Instant, forced=True)

    assert check.suitability == Suitability.NOT_RECOMMENDED
    assert set(check.seconds_per_picture) == {"drawings", "photos"}


def test_the_check_at_the_start_may_be_forced() -> None:
    startup = StartupCheck(lambda: replace(GOOD, memory=GIB), Instant, forced=True)

    startup.start()
    result = wait_for(startup)
    startup.stop()

    assert result.suitability == Suitability.NOT_RECOMMENDED


# Turning it on


@pytest.mark.parametrize(
    ("suitability", "allowed"),
    [
        (None, True),
        (Suitability.SUITABLE, True),
        (Suitability.NOT_RECOMMENDED, True),
        (Suitability.NOT_POSSIBLE, False),
    ],
)
def test_it_can_be_turned_on_unless_it_is_not_possible(
    library: Library, suitability: Suitability | None, allowed: bool
) -> None:
    check = None if suitability is None else HardwareCheck(suitability, GOOD, {}, ["Memory: 1.0 GB, at least 2.0 GB"])
    settings = AutoTaggingSettings(library.database, library.settings, library.tags, library.access, lambda: check)
    settings.turn(False)
    artwork = settings.categories()[1].category

    if allowed:
        settings.turn(True)
        settings.change_category(artwork, "learning", None, [], [])
        assert settings.is_on() and settings.category(artwork).mode == "learning"
    else:
        turning_on = (lambda: settings.turn(True), lambda: settings.change_category(artwork, "learning", None, [], []))
        for refused in turning_on:
            problem = raised_problem(refused)
            assert (problem.status, problem.code, problem.detail) == (
                409, "auto_tagging_not_possible", "Memory: 1.0 GB, at least 2.0 GB"
            )
        settings.change_category(artwork, "off", None, [], [])  # turning off always works
        assert not settings.is_on()


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


# Once, at the start


def test_the_check_at_the_start_runs_in_the_background_and_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    check = StartupCheck(lambda: replace(GOOD, cores=2), Instant)
    assert check.result() is None

    check.start()
    result = wait_for(check)
    check.stop()

    assert result.suitability == Suitability.NOT_RECOMMENDED
    [message] = [record.message for record in caplog.records if record.message.startswith("Auto tagging")]
    assert message.startswith("Auto tagging: not recommended; Cores: 2 of 4; per picture drawings ")


class Hanging:
    """A tagger process that answers only when it is stopped."""

    def __init__(self) -> None:
        self.asked = threading.Event()
        self.stopped = threading.Event()

    def fingerprint(self, model: str, pictures: list) -> set[str]:
        self.asked.set()
        self.stopped.wait()
        raise TaggerFailed("stopped")

    def stop(self) -> None:
        self.stopped.set()


def test_a_server_that_stops_ends_the_check_without_waiting() -> None:
    hanging = Hanging()
    check = StartupCheck(lambda: GOOD, lambda _file: hanging)
    check.start()
    assert hanging.asked.wait(60)

    stopping = threading.Thread(target=check.stop, daemon=True)  # so that a stop that waits fails, not hangs
    stopping.start()
    stopping.join(5)

    assert not stopping.is_alive()
    assert hanging.stopped.is_set()
    assert check.result() is None
