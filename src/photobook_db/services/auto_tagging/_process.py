# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tagger process: started by TaggerProcess, it reads requests from stdin and answers on stdout, one line of JSON
each. It runs at the lowest priority (but for the hardware check), without a network, and never opens the library's
database."""

import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from photobook_db.services.auto_tagging._fingerprints import Fingerprints, Picture
from photobook_db.services.auto_tagging._learning_requests import ApplyRequest, LearnRequest
from photobook_db.services.auto_tagging._models import MODELS, PictureModel, load_picture_model
from photobook_db.services.auto_tagging._network_lock import NetworkLockFailed, refuse_network

_LOWEST_PRIORITY = 19
NORMAL_PRIORITY = "--normal-priority"  # for the hardware check: it times the computer, not the moment's load

_logger = logging.getLogger(__name__)


def main(arguments: list[str]) -> None:
    models_folder, fingerprints_file, cores = Path(arguments[0]), Path(arguments[1]), int(arguments[2])
    os.environ["OPENBLAS_NUM_THREADS"] = str(cores)  # read by NumPy when it is imported
    lowest_priority = NORMAL_PRIORITY not in arguments
    run(lambda name: load_picture_model(models_folder, name, cores), fingerprints_file, lowest_priority)


def run(load_model: Callable[[str], PictureModel], fingerprints_file: Path, lowest_priority: bool = True) -> None:
    """Until stdin ends, which it also does when the server is gone."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)-9s tagger: %(message)s")
    answers = _answers_only()
    try:
        refuse_network()  # before any library is loaded that might use it
    except NetworkLockFailed as failure:
        _write(answers, {"refused": f"The tagger does not run without its network lock: {failure}"})
        return

    _write(answers, {"ready": True})  # before it gives way: a busy computer must not make the start time out
    if lowest_priority:
        _run_behind_everything_else()
    worker = _Worker(load_model, Fingerprints(fingerprints_file))
    for line in sys.stdin:
        _write(answers, worker.answer(json.loads(line)))


class _Worker:
    def __init__(self, load_model: Callable[[str], PictureModel], fingerprints: Fingerprints) -> None:
        self._load_model = load_model
        self._fingerprints = fingerprints
        self._loaded: tuple[str, PictureModel] | None = None

    def answer(self, request: dict[str, Any]) -> dict[str, Any]:
        if request["do"] == "fingerprint":
            return self._fingerprint(request)

        # NumPy: after the network lock, only when needed
        from photobook_db.services.auto_tagging import _duplicates, _learning

        if request["do"] == "find duplicates":
            return {"found": _duplicates.find_duplicates(self._fingerprints)}

        if request["do"] == "learn":
            return _learning.learn_category(LearnRequest.from_json(request), self._fingerprints).to_json()

        return _learning.apply_rules(ApplyRequest.from_json(request), self._fingerprints).to_json()

    def _fingerprint(self, request: dict[str, Any]) -> dict[str, Any]:
        """{"model": <name>, "pictures": [{"sha256", "revision", "path"}]} → {"failed": [<sha256>]}; the fingerprints of
        the others are saved then."""
        model = self._model(request["model"])
        vectors: list[tuple[Picture, bytes]] = []
        failed: list[str] = []
        for entry in request["pictures"]:
            picture = Picture(entry["sha256"], entry["revision"])
            try:
                vectors.append((picture, model.fingerprint(Path(entry["path"]))))
            except (OSError, ValueError) as error:
                _logger.warning("Could not read the picture %s: %s", entry["path"], error)
                failed.append(picture.sha256)

        self._fingerprints.save(MODELS[request["model"]].key, vectors)
        return {"failed": failed}

    def _model(self, name: str) -> PictureModel:
        """One at a time, as each takes up to 300 MB."""
        if self._loaded is None or self._loaded[0] != name:
            self._loaded = None
            self._loaded = (name, self._load_model(name))

        return self._loaded[1]


def _answers_only() -> TextIO:
    """The stdout the server reads. Anything a library prints goes to stderr, the server's log, instead."""
    answers = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    return answers


def _write(answers: TextIO, answer: dict[str, Any]) -> None:
    answers.write(json.dumps(answer) + "\n")
    answers.flush()


def _run_behind_everything_else() -> None:
    """The processor is the tagger's only while nothing else wants it."""
    os.nice(_LOWEST_PRIORITY)
    try:
        os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
    except OSError as error:
        _logger.info("The tagger runs at the lowest ordinary priority: %s", error)


if __name__ == "__main__":
    main(sys.argv[1:])
