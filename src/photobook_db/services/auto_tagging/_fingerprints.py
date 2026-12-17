# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The fingerprints of the library's pictures, in a file of their own beside the database: they can be made again, so
they are in no backup, and a damaged file is replaced."""

import logging
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_FORMAT = 1  # grows when the table or what a fingerprint holds changes; a file of another format is replaced
_BUSY_TIMEOUT_SECONDS = 5.0

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Picture:
    """What a fingerprint is of. Not the media item's id: SQLite may give a removed item's id to a new one."""

    sha256: str  # of the file as uploaded
    revision: int  # grows when the file changes, e.g. a saved rotation


class Fingerprints:
    """Used by the server and the tagger process at the same time; every call opens the file anew."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def prepare(self) -> None:
        """Makes the file, or replaces one that is damaged or of another format; once, when the server starts."""
        try:
            if self._is_usable():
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

    def save(self, model: str, vectors: Iterable[tuple[Picture, bytes]]) -> None:
        """All or nothing; a picture's older revision is replaced."""
        rows = [(bytes.fromhex(picture.sha256), model, picture.revision, vector) for picture, vector in vectors]
        with self._connection() as connection:
            connection.executemany("INSERT OR REPLACE INTO fingerprint VALUES (?, ?, ?, ?)", rows)

    def missing(self, model: str, pictures: Iterable[Picture]) -> list[Picture]:
        """Those without a fingerprint of their revision by that model, in the order given."""
        with self._connection() as connection:
            rows = connection.execute("SELECT sha256, revision FROM fingerprint WHERE model = ?", (model,))
            present = {Picture(sha256.hex(), revision) for sha256, revision in rows}

        return [picture for picture in pictures if picture not in present]

    def vectors(self, model: str, pictures: Iterable[Picture]) -> dict[Picture, bytes]:
        """Those that have one."""
        wanted = set(pictures)
        with self._connection() as connection:
            rows = connection.execute("SELECT sha256, revision, vector FROM fingerprint WHERE model = ?", (model,))
            found = ((Picture(sha256.hex(), revision), vector) for sha256, revision, vector in rows)
            return {picture: vector for picture, vector in found if picture in wanted}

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
