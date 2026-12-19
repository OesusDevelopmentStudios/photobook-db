# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Whether this computer can run the tagger, checked once per start: what it has, and how long a few pictures take."""

import hashlib
import logging
import math
import os
import platform
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from PIL import Image

from photobook_db.services.auto_tagging._fingerprints import Fingerprints, Picture
from photobook_db.services.auto_tagging._models import MODELS
from photobook_db.services.auto_tagging._tagger_process import TaggerFailed, TaggerProcess

GIB = 1024**3
MIN_CORES = 4
MIN_MEMORY = 4 * GIB
LEAST_MEMORY = 2 * GIB  # below it both models may not even fit
MIN_FREE_DISK = 1 * GIB  # for the fingerprints and the models' work
MAX_SECONDS_PER_PICTURE = 5.0
TIMED_PICTURES = 3
_PICTURE_SIDE = 448  # the larger model's input
# The vector instructions onnxruntime is fast with: AVX2 on Intel and AMD, the dot product on ARM (ARMv8.2)
_INSTRUCTIONS = {"x86_64": "avx2", "aarch64": "asimddp"}

_logger = logging.getLogger(__name__)


class Suitability(StrEnum):
    SUITABLE = "suitable"
    NOT_RECOMMENDED = "not_recommended"  # it can still be turned on
    NOT_POSSIBLE = "not_possible"


@dataclass(frozen=True)
class Machine:
    architecture: str
    has_instructions: bool  # those of _INSTRUCTIONS
    cores: int  # that the server may use
    memory: int  # bytes: the computer's, or a container's limit if lower
    free_disk: int  # bytes, in the data folder


@dataclass(frozen=True)
class HardwareCheck:
    suitability: Suitability
    machine: Machine
    seconds_per_picture: dict[str, float]  # by model, with all the tagger's cores; empty if not timed
    shortfalls: list[str]  # short facts: what is missed, or why it is not possible


class StartupCheck:
    """check_hardware(), once, in the background, when the server starts."""

    def __init__(
        self, machine: Callable[[], Machine], start_tagger: Callable[[Path], TaggerProcess], forced: bool = False
    ) -> None:
        """forced: as check_hardware()."""
        self._machine = machine
        self._start_tagger = start_tagger
        self._forced = forced
        self._result: HardwareCheck | None = None
        self._taggers: list[TaggerProcess] = []
        self._stopping = False
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="hardware check", daemon=True)
        self._thread.start()

    def result(self) -> HardwareCheck | None:
        """None while it runs."""
        return self._result

    def stop(self) -> None:
        """Ends its tagger process, if it still runs."""
        with self._lock:
            self._stopping = True
            taggers = list(self._taggers)
        for tagger in taggers:
            tagger.stop()
        if self._thread is not None:
            self._thread.join()

    def _run(self) -> None:
        machine = self._machine()
        try:
            check = check_hardware(machine, self._started, self._forced)
        except TaggerFailed as failure:  # the server stopped
            check = judged(machine, {}, str(failure), self._forced)

        if not self._stopping:
            self._result = check
            _logger.info("Auto tagging: %s", _described(check))

    def _started(self, fingerprints_file: Path) -> TaggerProcess:
        with self._lock:
            if self._stopping:
                raise TaggerFailed("The server stops")

            tagger = self._start_tagger(fingerprints_file)
            self._taggers.append(tagger)
            return tagger


def _described(check: HardwareCheck) -> str:
    parts = [check.suitability.value.replace("_", " "), *check.shortfalls]
    if check.seconds_per_picture:
        speeds = (f"{model} {seconds:.2f} s" for model, seconds in check.seconds_per_picture.items())
        parts.append(f"per picture {', '.join(speeds)}")

    return "; ".join(parts)


def check_hardware(
    machine: Machine, start_tagger: Callable[[Path], TaggerProcess], forced: bool = False
) -> HardwareCheck:
    """start_tagger: a tagger process with this fingerprints file; it gets one of its own here, in a temporary folder,
    so that the timed pictures stay out of the real one. forced: the admin installed it with --force-auto-tagging, so
    too little memory is only not recommended."""
    if machine.memory < LEAST_MEMORY and not forced:
        return judged(machine, {}, None)

    with tempfile.TemporaryDirectory() as folder:
        fingerprints_file = Path(folder) / "fingerprints.sqlite3"
        Fingerprints(fingerprints_file).prepare()  # as the server prepares the real one
        tagger = start_tagger(fingerprints_file)
        try:
            return judged(machine, timed(tagger, Path(folder)), None, forced)
        except TaggerFailed as error:
            return judged(machine, {}, str(error), forced)
        finally:
            tagger.stop()


def timed(tagger: TaggerProcess, folder: Path, clock: Callable[[], float] = time.monotonic) -> dict[str, float]:
    """Seconds per picture of each model, after a first picture that loads it. Raises TaggerFailed, also if a picture
    cannot be read."""
    pictures = [_sample_picture(folder, number) for number in range(TIMED_PICTURES + 1)]
    seconds: dict[str, float] = {}
    for model in MODELS:
        _fingerprint(tagger, model, pictures[:1])  # loads the model
        start = clock()
        _fingerprint(tagger, model, pictures[1:])
        seconds[model] = (clock() - start) / TIMED_PICTURES

    return seconds


def _fingerprint(tagger: TaggerProcess, model: str, pictures: list[tuple[Picture, Path]]) -> None:
    if tagger.fingerprint(model, pictures):
        raise TaggerFailed(f"The {model} model could not read a picture.")


def judged(
    machine: Machine, seconds_per_picture: dict[str, float], load_error: str | None, forced: bool = False
) -> HardwareCheck:
    """load_error: why the models did not load, if they did not. forced: too little memory is not recommended only."""
    if load_error is not None:
        return HardwareCheck(Suitability.NOT_POSSIBLE, machine, {}, [f"The picture models do not load: {load_error}"])
    too_little_memory = f"Memory: {_gib(machine.memory)}, at least {_gib(LEAST_MEMORY)}"
    if machine.memory < LEAST_MEMORY and not forced:
        return HardwareCheck(Suitability.NOT_POSSIBLE, machine, {}, [too_little_memory])

    shortfalls = []
    if not machine.has_instructions:
        wanted = _INSTRUCTIONS.get(machine.architecture)
        shortfalls.append(f"Processor: no {wanted.upper()}" if wanted else f"Processor: {machine.architecture}")
    if machine.cores < MIN_CORES:
        shortfalls.append(f"Cores: {machine.cores} of {MIN_CORES}")
    if machine.memory < LEAST_MEMORY:
        shortfalls.append(too_little_memory)
    elif machine.memory < MIN_MEMORY:
        shortfalls.append(f"Memory: {_gib(machine.memory)} of {_gib(MIN_MEMORY)}")
    if machine.free_disk < MIN_FREE_DISK:
        shortfalls.append(f"Free disk space: {_gib(machine.free_disk)} of {_gib(MIN_FREE_DISK)}")
    for model, seconds in seconds_per_picture.items():
        if seconds > MAX_SECONDS_PER_PICTURE:
            limit = f"at most {MAX_SECONDS_PER_PICTURE:.0f} s"
            shortfalls.append(f"{model.capitalize()} model: {seconds:.1f} s per picture, {limit}")

    suitability = Suitability.NOT_RECOMMENDED if shortfalls else Suitability.SUITABLE
    return HardwareCheck(suitability, machine, seconds_per_picture, shortfalls)


def this_machine(data_dir: Path, root: Path = Path("/")) -> Machine:
    """root: where /proc and /sys are, for tests."""
    architecture = platform.machine()
    return Machine(
        architecture,
        _has_instructions(architecture, root),
        _cores(root),
        _memory(root),
        shutil.disk_usage(data_dir).free,
    )


def _has_instructions(architecture: str, root: Path) -> bool:
    wanted = _INSTRUCTIONS.get(architecture)
    if wanted is None:
        return False

    for line in _text(root / "proc/cpuinfo").splitlines():
        name, _, value = line.partition(":")
        if name.strip() in ("flags", "Features"):
            return wanted in value.split()

    return False


def _cores(root: Path) -> int:
    cores = len(os.sched_getaffinity(0))
    for folder in _cgroup_folders(root):
        quota, _, period = _text(folder / "cpu.max").partition(" ")
        if quota.isdigit() and period.strip().isdigit():
            cores = min(cores, math.ceil(int(quota) / int(period)))

    return max(cores, 1)


def _memory(root: Path) -> int:
    memory = 0
    for line in _text(root / "proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            memory = int(line.split()[1]) * 1024

    limits = [root / "sys/fs/cgroup/memory/memory.limit_in_bytes"]  # cgroup v1
    limits += [folder / "memory.max" for folder in _cgroup_folders(root)]
    for limit in limits:
        value = _text(limit).strip()
        if value.isdigit():
            memory = min(memory, int(value))

    return memory


def _cgroup_folders(root: Path) -> list[Path]:
    """The process's own cgroup (v2) and those above it: each one's limits count."""
    own = next((line[3:] for line in _text(root / "proc/self/cgroup").splitlines() if line.startswith("0::")), "")
    folder = root / "sys/fs/cgroup" / own.strip().lstrip("/")
    base = root / "sys/fs/cgroup"
    folders = [folder]
    while folder != base and base in folder.parents:
        folder = folder.parent
        folders.append(folder)

    return folders


def _text(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _sample_picture(folder: Path, number: int) -> tuple[Picture, Path]:
    """A picture of noise, as no library picture is read here."""
    path = folder / f"sample_{number}.png"
    Image.frombytes("RGB", (_PICTURE_SIDE, _PICTURE_SIDE), os.urandom(_PICTURE_SIDE * _PICTURE_SIDE * 3)).save(path)
    return Picture(hashlib.sha256(path.read_bytes()).hexdigest(), 0), path


def _gib(size: int) -> str:
    return f"{size / GIB:.1f} GB"
