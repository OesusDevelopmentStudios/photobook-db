# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Choosing a picture model for a category from what its fingerprints tell about the tags."""

import numpy
import pytest

from photobook_db.services.auto_tagging._learner import Floats, Indices, TagExamples
from photobook_db.services.auto_tagging._model_choice import (
    COMPARED_ITEMS,
    better_model,
    comparison_is_due,
    items_to_compare,
    rank_models,
)

NONE = numpy.array([], numpy.int64)


def fingerprints(shows: numpy.ndarray, clearness: float) -> Floats:
    """In the first number an item differs by whether the tag is on it."""
    vectors = numpy.random.default_rng(2).normal(size=(len(shows), 32))
    vectors[:, 0] += shows * clearness
    return vectors.astype(numpy.float32)


@pytest.mark.parametrize(("drawings", "photos", "better"), [(5, 1, "drawings"), (1, 5, "photos"), (5, 5, "photos")])
def test_the_model_that_tells_the_tags_apart_wins(drawings: float, photos: float, better: str) -> None:
    """If both do, the faster one."""
    shows = numpy.random.default_rng(1).random(6000) < 0.1
    tags = {7: TagExamples(numpy.flatnonzero(shows), NONE, NONE)}
    tag_counts = numpy.full(6000, 2)
    vectors = {"drawings": fingerprints(shows, drawings), "photos": fingerprints(shows, photos)}
    read: dict[str, set[int]] = {"drawings": set(), "photos": set()}

    def load(name: str, items: Indices) -> Floats:
        read[name].update(items.tolist())
        return vectors[name][items]

    items = items_to_compare(tag_counts, tags)
    rankings = rank_models(
        items, tag_counts, tags, {name: lambda some, name=name: load(name, some) for name in vectors}
    )

    assert better_model(rankings) == better
    assert read["drawings"] == read["photos"] == set(items.tolist())  # no other picture has to be read


@pytest.mark.parametrize(
    ("rankings", "current", "better"),
    [
        ({"drawings": 0.61, "photos": 0.60}, None, "photos"),  # about equal: the faster one
        ({"drawings": 0.65, "photos": 0.60}, None, "drawings"),
        ({"drawings": 0.61, "photos": 0.60}, "drawings", "drawings"),  # not worth reading everything again
        ({"drawings": 0.60, "photos": 0.61}, "drawings", "drawings"),
        ({"drawings": 0.60, "photos": 0.65}, "drawings", "photos"),
    ],
)
def test_a_change_needs_a_clear_gain(rankings: dict[str, float], current: str | None, better: str) -> None:
    assert better_model(rankings, current) == better


def test_compares_on_a_few_items_with_examples_of_every_tag() -> None:
    size = 50_000
    rare = numpy.arange(40_000, 40_070)
    common = numpy.arange(0, size, 2)
    tag_counts = numpy.zeros(size, numpy.int64)
    tag_counts[common] = 1
    tag_counts[rare] = 1
    tags = {1: TagExamples(common, NONE, NONE), 2: TagExamples(rare, NONE, NONE)}

    items = items_to_compare(tag_counts, tags)

    assert len(items) == COMPARED_ITEMS
    assert (numpy.diff(items) > 0).all()
    assert numpy.isin(items, rare).sum() >= 60
    assert numpy.isin(items, common).sum() > 1000
    assert (tag_counts[items] > 0).all()  # others would tell nothing


def test_the_rarest_tags_are_compared_first() -> None:
    """There is no room for examples of all twenty-one."""
    common = {key: TagExamples(numpy.arange(key, 42_000, 21), NONE, NONE) for key in range(1, 21)}
    rare = numpy.arange(0, 42_000, 700)

    items = items_to_compare(numpy.ones(42_000, numpy.int64), common | {99: TagExamples(rare, NONE, NONE)})

    assert numpy.isin(rare, items).all()


def test_a_small_category_is_compared_whole() -> None:
    tags = {1: TagExamples(numpy.arange(60), NONE, NONE)}

    assert items_to_compare(numpy.ones(90, numpy.int64), tags).tolist() == list(range(90))


@pytest.mark.parametrize(("now", "then", "due"), [(60, None, True), (119, 60, False), (120, 60, True)])
def test_compares_again_when_twice_as_many_items_are_tagged(now: int, then: int | None, due: bool) -> None:
    assert comparison_is_due(now, then) is due
