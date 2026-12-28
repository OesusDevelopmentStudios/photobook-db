# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Finding pictures that are nearly the same, with fingerprints of known likeness."""

import math
from pathlib import Path

import numpy
import pytest

from photobook_db.services.auto_tagging import Fingerprints
from photobook_db.services.auto_tagging import _duplicates
from photobook_db.services.auto_tagging._duplicates import find_duplicates
from photobook_db.services.auto_tagging._fingerprints import Picture

SIZE = 40  # numbers in a fingerprint


@pytest.fixture
def store(tmp_path: Path) -> Fingerprints:
    prepared = Fingerprints(tmp_path / "autotag.sqlite3")
    prepared.prepare()
    return prepared


def name(number: int) -> str:
    return f"{number:064x}"


def fingerprint(subject: int, likeness: float = 1.0) -> bytes:
    """Of a picture of the subject, as like the plainest one of it as asked; two subjects have nothing in common."""
    vector = numpy.zeros(SIZE, numpy.float32)
    vector[2 * subject], vector[2 * subject + 1] = likeness, math.sqrt(1 - likeness**2)
    return vector.astype("<f2").tobytes()


def save(store: Fingerprints, vectors: dict[int, bytes], model: str = "drawings-1") -> None:
    store.save(model, [(Picture(name(number), 0), vector) for number, vector in vectors.items()])


def found(store: Fingerprints) -> list[tuple[int, int, float]]:
    return [(int(pair.first, 16), int(pair.second, 16), round(pair.likeness, 2)) for pair in store.duplicates()]


@pytest.fixture(params=[1, 2, 3, 2000])
def compared_at_once(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pairs within one part and across two, and a last part that is not full"""
    monkeypatch.setattr(_duplicates, "_COMPARED_AT_ONCE", request.param)


@pytest.mark.usefixtures("compared_at_once")
def test_finds_each_pair_once_the_most_alike_first(store: Fingerprints) -> None:
    save(store, {
        1: fingerprint(0),
        2: fingerprint(1),
        3: fingerprint(2),
        4: fingerprint(1, 0.985),
        5: fingerprint(0, 0.97),  # not alike enough
        6: fingerprint(3),
        7: fingerprint(2),
    })

    assert find_duplicates(store) == 2

    assert found(store) == [(3, 7, 1.0), (2, 4, 0.98)]


def test_a_likeness_is_never_above_1(store: Fingerprints) -> None:
    longer = (numpy.frombuffer(fingerprint(0), "<f2") * 1.001).astype("<f2").tobytes()  # as rounding may leave it
    save(store, {1: longer, 2: longer})

    find_duplicates(store)

    assert [pair.likeness for pair in store.duplicates()] == [1.0]


def test_a_pair_of_both_models_counts_once_with_its_higher_likeness(store: Fingerprints) -> None:
    save(store, {1: fingerprint(0), 2: fingerprint(0, 0.985)}, "drawings-1")
    save(store, {1: fingerprint(0), 2: fingerprint(0), 3: fingerprint(1), 4: fingerprint(1)}, "photos-1")

    assert find_duplicates(store) == 2

    assert found(store) == [(1, 2, 1.0), (3, 4, 1.0)]


@pytest.mark.usefixtures("compared_at_once")
def test_of_too_many_pairs_it_keeps_the_most_alike(store: Fingerprints, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_duplicates, "MOST_PAIRS", 2)
    save(store, {
        1: fingerprint(0),
        2: fingerprint(0, 0.982),
        3: fingerprint(1),
        4: fingerprint(1, 0.99),
        5: fingerprint(2),
        6: fingerprint(2, 0.985),
        7: fingerprint(3),
        8: fingerprint(3),
    })

    assert find_duplicates(store) == 2

    assert [(first, second) for first, second, _likeness in found(store)] == [(7, 8), (3, 4)]


def test_a_new_search_replaces_what_was_found(store: Fingerprints) -> None:
    save(store, {1: fingerprint(0), 2: fingerprint(0)})
    find_duplicates(store)
    save(store, {2: fingerprint(1), 3: fingerprint(1)})  # 2 has another file now

    find_duplicates(store)

    assert found(store) == [(2, 3, 1.0)]


def test_a_library_without_fingerprints_has_none(store: Fingerprints) -> None:
    assert find_duplicates(store) == 0
    assert store.duplicates() == []
