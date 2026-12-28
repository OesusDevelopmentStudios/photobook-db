# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Finds pictures that are nearly the same, by comparing the fingerprints of all of them. Only in the tagger process, as
it needs NumPy. Works in square parts, so that its memory does not grow with what it finds."""

import numpy
from numpy.typing import NDArray

from photobook_db.services.auto_tagging._fingerprints import DuplicatePair, Fingerprints
from photobook_db.services.auto_tagging._models import MODELS

ALIKE_FROM = 0.98  # of pairs judged by hand: from here up most are the same picture, below only a few
MOST_PAIRS = 10_000  # by each model, the most alike: hundreds of empty pages would make a pair of any two of them
_COMPARED_AT_ONCE = 2000  # pictures with as many others


def find_duplicates(store: Fingerprints) -> int:
    """Saves the pairs in place of those found before; gives how many."""
    likeness: dict[tuple[str, str], float] = {}
    for model in MODELS.values():
        for pair in _alike(store, model.key):
            pictures = (pair.first, pair.second)
            likeness[pictures] = max(pair.likeness, likeness.get(pictures, 0.0))

    store.save_duplicates(DuplicatePair(*pictures, value) for pictures, value in likeness.items())
    return len(likeness)


def _alike(store: Fingerprints, model: str) -> list[DuplicatePair]:
    names: list[str] = []
    stored = bytearray()
    for sha256, vector in store.every_vector(model):
        names.append(sha256)
        stored += vector

    if not names:
        return []

    vectors = numpy.frombuffer(stored, "<f2").reshape(len(names), -1)
    values, firsts, seconds = _most_alike(vectors)
    return [
        DuplicatePair(names[first], names[second], min(value, 1.0))  # a little above 1 by rounding
        for value, first, second in zip(values.tolist(), firsts.tolist(), seconds.tolist())
    ]


def _most_alike(vectors: NDArray[numpy.float16]) -> tuple[NDArray, NDArray, NDArray]:
    """The likeness of each pair and the places of its two pictures, the lower one first."""
    values = numpy.empty(0, numpy.float32)
    firsts = seconds = numpy.empty(0, numpy.int64)
    for top in range(0, len(vectors), _COMPARED_AT_ONCE):
        rows = vectors[top:top + _COMPARED_AT_ONCE].astype(numpy.float32)
        for left in range(top, len(vectors), _COMPARED_AT_ONCE):
            products = rows @ vectors[left:left + _COMPARED_AT_ONCE].astype(numpy.float32).T
            if left == top:
                products = numpy.triu(products, 1)  # each pair once, and no picture with itself

            places = numpy.flatnonzero(products >= ALIKE_FROM)
            values = numpy.concatenate([values, products.ravel()[places]])
            firsts = numpy.concatenate([firsts, top + places // products.shape[1]])
            seconds = numpy.concatenate([seconds, left + places % products.shape[1]])
            if len(values) > MOST_PAIRS:
                kept = numpy.argpartition(values, -MOST_PAIRS)[-MOST_PAIRS:]
                values, firsts, seconds = values[kept], firsts[kept], seconds[kept]

    return values, firsts, seconds
