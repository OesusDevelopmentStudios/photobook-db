# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tagger's file beside the database: the fingerprints of the library's pictures, and what was learned from them
(each category's picture model and its rules). All of it can be made again, so it is in no backup, and a damaged file is
replaced."""

import json
import logging
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

FINGERPRINTS_FILE_NAME = "autotag.sqlite3"  # in the data folder
_FORMAT = 1  # grows when the table or what a fingerprint holds changes; a file of another format is replaced
_BUSY_TIMEOUT_SECONDS = 5.0
_LOOKED_UP_AT_MOST = 900  # pictures; for more, all of the model's fingerprints are read (SQLite before 3.32 takes at
# most 999 values in a statement)

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Picture:
    """What a fingerprint is of. Not the media item's id: SQLite may give a removed item's id to a new one."""

    sha256: str  # of the file as uploaded
    revision: int  # grows when the file changes, e.g. a saved rotation


@dataclass(frozen=True)
class ModelChoice:
    """A category's picture model, chosen by comparing both."""

    model: str
    tagged_items: int  # items with human tags when it was chosen: compared again when they have doubled
    rankings: dict[str, float]  # by model


@dataclass(frozen=True)
class StoredRule:
    """A learned tag's rule, as the learner gives it."""

    weights: bytes  # float32
    bias: float
    add_from: float
    take_back_below: float


class Fingerprints:
    """Used by the server and the tagger process at the same time; every call opens the file anew."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def prepare(self) -> None:
        """Makes the file, or replaces one that is damaged or of another format; once, when the server starts."""
        try:
            if self._is_usable():
                self._prepare_learned()
                return
        except sqlite3.DatabaseError as error:
            _logger.warning("The fingerprints in %s are damaged (%s); they are made again", self._path, error)

        for suffix in ("", "-wal", "-shm"):
            self._path.with_name(f"{self._path.name}{suffix}").unlink(missing_ok=True)

        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                "CREATE TABLE fingerprint (sha256 BLOB NOT NULL, model TEXT NOT NULL, revision INTEGER NOT NULL, "
                "vector BLOB NOT NULL, PRIMARY KEY (sha256, model)) WITHOUT ROWID"
            )
            connection.execute(f"PRAGMA user_version = {_FORMAT}")

        self._prepare_learned()

    def _prepare_learned(self) -> None:
        """Also in a file from before they were kept: its fingerprints took hours to make."""
        with self._connection() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS model_choice (category TEXT PRIMARY KEY, model TEXT NOT NULL, "
                "tagged_items INTEGER NOT NULL, rankings TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS learned_rule (category TEXT NOT NULL, tag TEXT NOT NULL, "
                "model TEXT NOT NULL, weights BLOB NOT NULL, bias REAL NOT NULL, add_from REAL NOT NULL, "
                "take_back_below REAL NOT NULL, PRIMARY KEY (category, tag))"
            )

    def save(self, model: str, vectors: Iterable[tuple[Picture, bytes]]) -> None:
        """All or nothing; a picture's older revision is replaced."""
        rows = [(bytes.fromhex(picture.sha256), model, picture.revision, vector) for picture, vector in vectors]
        with self._connection() as connection:
            connection.executemany("INSERT OR REPLACE INTO fingerprint VALUES (?, ?, ?, ?)", rows)

    def missing(self, model: str, pictures: Iterable[Picture]) -> list[Picture]:
        """Those without a fingerprint of their revision by that model, in the order given."""
        pictures = list(pictures)
        with self._connection() as connection:
            present = self._found(connection, model, set(pictures), "x''")  # without the vectors

        return [picture for picture in pictures if picture not in present]

    def vectors(self, model: str, pictures: Iterable[Picture]) -> dict[Picture, bytes]:
        """Those that have one."""
        with self._connection() as connection:
            return self._found(connection, model, set(pictures), "vector")

    @staticmethod
    def _found(connection: sqlite3.Connection, model: str, pictures: set[Picture], column: str) -> dict[Picture, bytes]:
        """A few are looked up one by one: all of a model's fingerprints may be hundreds of megabytes. For many, reading
        all of them is quicker."""
        query = f"SELECT sha256, revision, {column} FROM fingerprint WHERE model = ?"
        hashes = {bytes.fromhex(picture.sha256) for picture in pictures}
        if len(hashes) <= _LOOKED_UP_AT_MOST:
            rows = connection.execute(f"{query} AND sha256 IN ({', '.join('?' * len(hashes))})", (model, *hashes))
        else:
            rows = connection.execute(query, (model,))
        found = ((Picture(sha256.hex(), revision), one) for sha256, revision, one in rows)
        return {picture: one for picture, one in found if picture in pictures}

    def model_choice(self, category: str) -> ModelChoice | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT model, tagged_items, rankings FROM model_choice WHERE category = ?", (category,)
            ).fetchone()

        return None if row is None else ModelChoice(row[0], row[1], json.loads(row[2]))

    def save_model_choice(self, category: str, choice: ModelChoice) -> None:
        with self._connection() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO model_choice VALUES (?, ?, ?, ?)",
                (category, choice.model, choice.tagged_items, json.dumps(choice.rankings)),
            )

    def rules(self, category: str, model: str) -> dict[str, StoredRule]:
        """By tag; only those learned from this model's fingerprints."""
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT tag, weights, bias, add_from, take_back_below FROM learned_rule "
                "WHERE category = ? AND model = ?",
                (category, model),
            ).fetchall()

        return {tag: StoredRule(*rule) for tag, *rule in rows}

    def save_rules(self, category: str, model: str, rules: dict[str, StoredRule]) -> None:
        """In place of the category's rules before."""
        with self._connection() as connection:
            connection.execute("DELETE FROM learned_rule WHERE category = ?", (category,))
            connection.executemany(
                "INSERT INTO learned_rule VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (category, tag, model, rule.weights, rule.bias, rule.add_from, rule.take_back_below)
                    for tag, rule in rules.items()
                ],
            )

    def forget_categories(self, categories: Iterable[str]) -> None:
        """Their model choice and rules: they were renamed, merged or deleted."""
        self._forget("IN", categories)

    def forget_categories_except(self, kept: Iterable[str]) -> None:
        """The model choice and rules of all other categories."""
        self._forget("NOT IN", kept)

    def _forget(self, operator: str, categories: Iterable[str]) -> None:
        names = json.dumps(list(categories))
        with self._connection() as connection:
            for table in ("model_choice", "learned_rule"):
                query = f"DELETE FROM {table} WHERE category {operator} (SELECT value FROM json_each(?))"
                connection.execute(query, (names,))

    def remove_others(self, kept: Iterable[str]) -> int:
        """Drops the fingerprints of every file but these (by SHA-256), e.g. of media deleted for good. Gives how
        many."""
        with self._connection() as connection:
            connection.execute("CREATE TEMP TABLE kept (sha256 BLOB PRIMARY KEY) WITHOUT ROWID")
            connection.executemany("INSERT OR IGNORE INTO kept VALUES (?)", ((bytes.fromhex(one),) for one in kept))
            return connection.execute(
                "DELETE FROM fingerprint WHERE sha256 NOT IN (SELECT sha256 FROM kept)"
            ).rowcount

    def _is_usable(self) -> bool:
        if not self._path.exists():
            return False

        with self._connection() as connection:
            [file_format] = connection.execute("PRAGMA user_version").fetchone()
            [state] = connection.execute("PRAGMA quick_check(1)").fetchone()

        if state != "ok":
            raise sqlite3.DatabaseError(state)

        return file_format == _FORMAT

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """One transaction, undone if it fails."""
        connection = sqlite3.connect(self._path, timeout=_BUSY_TIMEOUT_SECONDS)
        try:
            with connection:
                yield connection
        finally:
            connection.close()
