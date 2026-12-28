# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tagger's file of fingerprints and of what it learned: kept by picture and model, replaced when damaged."""

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from photobook_db.services.auto_tagging import Fingerprints
from photobook_db.services.auto_tagging import _fingerprints
from photobook_db.services.auto_tagging._fingerprints import DuplicatePair, ModelChoice, Picture, StoredRule

HOUSE, TREE, BARN = Picture("a1" * 32, 0), Picture("b2" * 32, 0), Picture("c3" * 32, 0)
TURNED_HOUSE = Picture(HOUSE.sha256, 1)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "autotag.sqlite3"


@pytest.fixture
def fingerprints(path: Path) -> Fingerprints:
    prepared = Fingerprints(path)
    prepared.prepare()
    return prepared


@pytest.fixture(params=["looked up", "all read"])
def both_ways(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """A few pictures are looked up one by one; for many, all of the model's fingerprints are read."""
    if request.param == "all read":
        monkeypatch.setattr(_fingerprints, "_LOOKED_UP_AT_MOST", 0)


@pytest.mark.usefixtures("both_ways")
def test_says_which_pictures_have_none(fingerprints: Fingerprints) -> None:
    fingerprints.save("drawings-1", [(HOUSE, b"house"), (BARN, b"barn")])

    assert fingerprints.missing("drawings-1", [TREE, HOUSE]) == [TREE]
    assert fingerprints.missing("photos-1", [TREE, HOUSE]) == [TREE, HOUSE]  # each model makes its own
    assert fingerprints.vectors("drawings-1", [TREE, HOUSE]) == {HOUSE: b"house"}


@pytest.mark.usefixtures("both_ways")
def test_a_changed_file_needs_a_new_one(fingerprints: Fingerprints) -> None:
    fingerprints.save("drawings-1", [(HOUSE, b"house")])

    assert fingerprints.missing("drawings-1", [TURNED_HOUSE]) == [TURNED_HOUSE]
    fingerprints.save("drawings-1", [(TURNED_HOUSE, b"turned")])
    assert fingerprints.vectors("drawings-1", [HOUSE, TURNED_HOUSE]) == {TURNED_HOUSE: b"turned"}


def test_more_pictures_than_sqlite_takes_values_in_one_statement(
    fingerprints: Fingerprints, monkeypatch: pytest.MonkeyPatch
) -> None:
    fingerprints.save("drawings-1", [(HOUSE, b"house"), (TREE, b"tree")])
    connect = sqlite3.connect

    def connect_with_a_low_limit(*arguments: Any, **options: Any) -> sqlite3.Connection:
        connection = connect(*arguments, **options)
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 3)
        return connection

    monkeypatch.setattr(_fingerprints.sqlite3, "connect", connect_with_a_low_limit)
    monkeypatch.setattr(_fingerprints, "_LOOKED_UP_AT_MOST", 2)  # with the model, as many values as SQLite takes

    assert fingerprints.missing("drawings-1", [HOUSE, BARN]) == [BARN]
    assert fingerprints.missing("drawings-1", [HOUSE, TREE, BARN]) == [BARN]
    assert fingerprints.vectors("drawings-1", [HOUSE, TREE, BARN]) == {HOUSE: b"house", TREE: b"tree"}


def test_drops_those_of_files_that_are_gone(fingerprints: Fingerprints) -> None:
    fingerprints.save("drawings-1", [(HOUSE, b"house"), (TREE, b"tree")])

    assert fingerprints.remove_others([TREE.sha256]) == 1

    assert fingerprints.missing("drawings-1", [HOUSE, TREE]) == [HOUSE]


def test_forgets_what_was_learned_of_categories(fingerprints: Fingerprints) -> None:
    rule = StoredRule(b"\0\0\0\0", 0.0, 0.5, 0.1)
    for category in ("category:artwork", "category:merged", "category:other"):
        fingerprints.save_model_choice(category, ModelChoice("drawings", 10, {}))
        fingerprints.save_rules(category, "drawings-1", {"general:house": rule})

    fingerprints.forget_categories(["category:merged"])
    merged = fingerprints.model_choice("category:merged"), fingerprints.rules("category:merged", "drawings-1")
    other = fingerprints.model_choice("category:other")
    fingerprints.forget_categories_except(["category:artwork"])

    assert merged == (None, {})
    assert other == ModelChoice("drawings", 10, {})
    assert fingerprints.model_choice("category:other") is None
    assert fingerprints.rules("category:other", "drawings-1") == {}
    assert fingerprints.model_choice("category:artwork") == ModelChoice("drawings", 10, {})
    assert fingerprints.rules("category:artwork", "drawings-1") == {"general:house": rule}


def test_they_outlast_a_restart(fingerprints: Fingerprints, path: Path) -> None:
    fingerprints.save("drawings-1", [(HOUSE, b"house")])

    again = Fingerprints(path)
    again.prepare()

    assert again.missing("drawings-1", [HOUSE]) == []


def _scribble(path: Path) -> None:
    path.write_bytes(b"not a database" * 100)


def _tear(path: Path) -> None:
    """Half of it is lost, as after a full disk; the start, which names the format, is fine."""
    content = path.read_bytes()
    path.write_bytes(content[: len(content) // 2])


def _age(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version = 99")

    connection.close()


@pytest.mark.parametrize("damage", [_scribble, _tear, _age])
def test_a_damaged_or_foreign_file_is_replaced(
    fingerprints: Fingerprints, path: Path, damage: Callable[[Path], None]
) -> None:
    pictures = [Picture(f"{index:064x}", 0) for index in range(50)]
    fingerprints.save("drawings-1", [(picture, b"x" * 1536) for picture in pictures])
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    connection.close()
    damage(path)

    fingerprints.prepare()

    assert fingerprints.missing("drawings-1", pictures) == pictures
    fingerprints.save("drawings-1", [(HOUSE, b"house")])
    assert fingerprints.missing("drawings-1", [HOUSE]) == []


# What was learned


RULE = StoredRule(b"\x00" * 8, 0.5, 1.0, -1.0)


def test_keeps_each_categorys_model_choice(fingerprints: Fingerprints) -> None:
    choice = ModelChoice("photos", 120, {"drawings": 0.5, "photos": 0.7})
    fingerprints.save_model_choice("category:scraps", choice)

    assert fingerprints.model_choice("category:scraps") == choice
    assert fingerprints.model_choice("category:notes") is None


def test_a_categorys_rules_replace_those_before_and_belong_to_their_model(fingerprints: Fingerprints) -> None:
    fingerprints.save_rules("category:scraps", "drawings-1", {"general:house": RULE, "general:tree": RULE})
    fingerprints.save_rules("category:notes", "drawings-1", {"general:tree": RULE})

    fingerprints.save_rules("category:scraps", "drawings-1", {"general:kid": RULE})

    assert fingerprints.rules("category:scraps", "drawings-1") == {"general:kid": RULE}
    assert fingerprints.rules("category:scraps", "drawings-2") == {}  # a newer model needs new rules
    assert fingerprints.rules("category:notes", "drawings-1") == {"general:tree": RULE}


def test_the_duplicates_found_last_replace_those_before(fingerprints: Fingerprints) -> None:
    alike = DuplicatePair(HOUSE.sha256, TREE.sha256, 0.98)
    more_alike = DuplicatePair(TREE.sha256, BARN.sha256, 0.99)
    fingerprints.save_duplicates([DuplicatePair(HOUSE.sha256, BARN.sha256, 1.0)])

    fingerprints.save_duplicates([alike, more_alike])

    assert fingerprints.duplicates() == [more_alike, alike]


def test_a_file_from_before_keeps_its_fingerprints_and_learns_to_keep_rules(path: Path) -> None:
    with sqlite3.connect(path) as connection:  # as the file was made before rules were kept
        connection.execute(
            "CREATE TABLE fingerprint (sha256 BLOB NOT NULL, model TEXT NOT NULL, revision INTEGER NOT NULL, "
            "vector BLOB NOT NULL, PRIMARY KEY (sha256, model)) WITHOUT ROWID"
        )
        house = (bytes.fromhex(HOUSE.sha256), b"x")
        connection.execute("INSERT INTO fingerprint VALUES (?, 'drawings-1', 0, ?)", house)
        connection.execute("PRAGMA user_version = 1")
    connection.close()

    fingerprints = Fingerprints(path)
    fingerprints.prepare()
    fingerprints.save_rules("category:scraps", "drawings-1", {"general:house": RULE})

    assert fingerprints.vectors("drawings-1", [HOUSE]) == {HOUSE: b"x"}
    assert fingerprints.duplicates() == []
    assert fingerprints.rules("category:scraps", "drawings-1") == {"general:house": RULE}
