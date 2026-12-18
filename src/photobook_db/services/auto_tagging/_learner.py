# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Learns the users' tags of one category from the fingerprints of its items: for each tag a rule that gives any item a
score, and two limits for it. Only arithmetic, and the same input gives the same rules."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

import numpy
from numpy.typing import NDArray

Floats = NDArray[numpy.float32]
Indices = NDArray[numpy.int64]  # of the category's items, in the order they were imported

# However large the category, it is learned from so many items at most; the test looks at all of them.
MAX_LEARNED_ITEMS = 20_000
# How much an item counts for learning. One without the tag may just not have been tagged completely, above all if it
# has few tags. In the test all count alike: else it promises more than it keeps (measured on photos whose tags are all
# known, some of them hidden).
SURE_NO_WEIGHT = 3.0  # a user removed the tag from it
WEAK_NO_WEIGHT = 0.3
FULLY_TAGGED = 2  # human tags from which on a missing one counts as a no

_PARTS = 5  # of the items for the test: each part is predicted by what the others teach
_LARGEST_BLOCK = 25  # neighbours that stay in one part: pictures imported together are often nearly the same
_TAGS_AT_ONCE = 64
_LOADED_AT_ONCE = 10_000
_STEPS = 250
_STRICTNESS = 3.0  # against learning single pictures by heart; less of it the more items there are


@dataclass(frozen=True)
class TagExamples:
    yes: Indices  # items a human gave the tag
    removed: Indices  # items a human took it off, for good
    # Items that have it from the tagger. They count as without it: the tagger does not teach itself. Leaving them out
    # instead let it feed on itself: it adds a tag to the "no" items it confuses most, so the test without them was
    # easier the next time, the limit lower, and more was added each time.
    automatic: Indices


@dataclass(frozen=True)
class Rule:
    weights: Floats
    bias: float
    add_from: float  # the score from which an item gets the tag
    take_back_below: float  # the score below which it loses it again, if the tagger added it


@dataclass(frozen=True)
class LearnedTag:
    accuracy: float  # in the test: the share of right ones among the items it would add the tag to
    found: float  # in the test: the share of the human examples among them
    ranking: float  # in the test: 1 if every right item scores above every other; to compare models with
    rule: Rule | None  # None: not accurate enough


def learn(
    human_tag_counts: Indices,
    tags: Mapping[int, TagExamples],
    load: Callable[[Indices], Floats],
    min_accuracy: float,
) -> dict[int, LearnedTag]:
    """human_tag_counts: for each item of the category, how many tags it has from humans; tags: those with enough
    examples, by any key; load: the fingerprints of some items, as rows; it is asked for a few thousand at a time."""
    if not tags:
        return {}

    known = _items_that_tell(human_tag_counts, tags)
    parts = _parts(len(known))
    chosen = _choice(known, tags, len(human_tag_counts))
    vectors = load(known[chosen]).astype(numpy.float32)
    middle, spread = vectors.mean(axis=0), float(vectors.std())
    lessons = [_Lesson((vectors - middle) / spread, numpy.ones(len(vectors), bool))]
    lessons += [_Lesson(lessons[0].vectors, parts[chosen] != part) for part in range(_PARTS)]

    learned: dict[int, LearnedTag] = {}
    keys = list(tags)
    for start in range(0, len(keys), _TAGS_AT_ONCE):
        batch = keys[start:start + _TAGS_AT_ONCE]
        answers, weights = _answers([tags[key] for key in batch], known[chosen], human_tag_counts)
        # Slopes and offsets for the fingerprints as they are stored
        fits = [(slopes / spread, offsets - middle @ slopes / spread) for slopes, offsets in (
            lesson.fit(answers, weights) for lesson in lessons
        )]
        predicted = numpy.empty((len(known), len(batch)), numpy.float32)
        for first in range(0, len(known), _LOADED_AT_ONCE):
            rows = slice(first, first + _LOADED_AT_ONCE)
            loaded = load(known[rows]).astype(numpy.float32)
            for part, (slopes, offsets) in enumerate(fits[1:]):
                inside = parts[rows] == part
                predicted[first + numpy.flatnonzero(inside)] = loaded[inside] @ slopes + offsets

        slopes, offsets = fits[0]
        for column, key in enumerate(batch):
            right = numpy.isin(known, tags[key].yes)
            test = _test(predicted[:, column], right, min_accuracy)
            rule = None
            if test.add_from is not None and test.take_back_below is not None:
                rule = Rule(slopes[:, column], float(offsets[column]), test.add_from, test.take_back_below)

            learned[key] = LearnedTag(test.accuracy, test.found, test.ranking, rule)

    return learned


def scores(vectors: Floats, rule: Rule) -> Floats:
    return vectors.astype(numpy.float32) @ rule.weights + rule.bias


def _items_that_tell(human_tag_counts: Indices, tags: Mapping[int, TagExamples]) -> Indices:
    """In their order; items nobody tagged say nothing."""
    tell = human_tag_counts > 0
    for examples in tags.values():
        tell[examples.yes] = tell[examples.removed] = True

    return numpy.flatnonzero(tell)


def _choice(known: Indices, tags: Mapping[int, TagExamples], item_count: int) -> Indices:
    """Places in `known` to learn from. Of too many, the items of the tags with the fewest examples come first, up to
    half; the rest is a random choice."""
    if len(known) <= MAX_LEARNED_ITEMS:
        return numpy.arange(len(known))

    taken = numpy.zeros(item_count, bool)
    for examples in sorted(tags.values(), key=lambda one: len(one.yes)):
        with_these = taken.copy()
        with_these[examples.yes] = with_these[examples.removed] = True
        if with_these.sum() > MAX_LEARNED_ITEMS // 2:
            break

        taken = with_these

    first = numpy.flatnonzero(taken[known])
    others = numpy.flatnonzero(~taken[known])
    drawn = numpy.random.default_rng(0).choice(others, MAX_LEARNED_ITEMS - len(first), replace=False)
    return numpy.sort(numpy.concatenate([first, drawn]))


def _answers(examples: list[TagExamples], chosen: Indices, human_tag_counts: Indices) -> tuple[Floats, Floats]:
    """Items by tags: 1 for yes, and how much each answer counts for learning."""
    place = numpy.full(len(human_tag_counts), -1)
    place[chosen] = numpy.arange(len(chosen))
    answers = numpy.zeros((len(chosen), len(examples)), numpy.float32)
    sure = human_tag_counts[chosen] >= FULLY_TAGGED
    weights = numpy.where(sure, 1.0, WEAK_NO_WEIGHT).astype(numpy.float32)[:, None].repeat(len(examples), axis=1)
    for column, tag in enumerate(examples):
        for items, answer, weight in ((tag.removed, 0.0, SURE_NO_WEIGHT), (tag.yes, 1.0, 1.0)):
            rows = place[items]
            rows = rows[rows >= 0]
            answers[rows, column] = answer
            weights[rows, column] = weight

    return answers, weights


def _parts(count: int) -> NDArray[numpy.int64]:
    """The part each item belongs to, in blocks of neighbours."""
    block = max(1, min(_LARGEST_BLOCK, count // (10 * _PARTS)))
    blocks = numpy.random.default_rng(0).permutation(count // block + 1)
    return blocks[numpy.arange(count) // block] % _PARTS


class _Lesson:
    """Some of the items' fingerprints, to learn any number of tags from."""

    def __init__(self, vectors: Floats, taught: NDArray[numpy.bool_]) -> None:
        self.vectors = vectors
        self._taught = taught
        chosen = vectors[taught]
        padded = numpy.column_stack([chosen, numpy.ones(len(chosen), numpy.float32)])
        self._steepest = 0.25 * float(numpy.linalg.eigvalsh(padded.T @ padded)[-1])

    def fit(self, answers: Floats, weights: Floats) -> tuple[Floats, Floats]:
        """Logistic regression for each tag (column), all at once, by accelerated gradient steps. Gives a column of
        slopes and an offset per tag."""
        vectors, answers, weights = self.vectors[self._taught], answers[self._taught], weights[self._taught]
        totals = numpy.maximum(weights.sum(axis=0), 1)
        penalty = _STRICTNESS / len(vectors) ** 0.5
        step = 1 / (self._steepest * weights.max(axis=0) / totals + penalty)  # the longest that cannot overshoot
        slopes = ahead = numpy.zeros((vectors.shape[1], answers.shape[1]), numpy.float32)
        offsets = offsets_ahead = numpy.zeros(answers.shape[1], numpy.float32)
        momentum = 1.0
        for _ in range(_STEPS):
            errors = weights * (_probability(vectors @ ahead + offsets_ahead) - answers) / totals
            next_slopes = (ahead - step * (vectors.T @ errors + penalty * ahead)).astype(numpy.float32)
            next_offsets = (offsets_ahead - step * errors.sum(axis=0)).astype(numpy.float32)
            next_momentum = (1 + (1 + 4 * momentum**2) ** 0.5) / 2
            further = numpy.float32((momentum - 1) / next_momentum)
            ahead = next_slopes + further * (next_slopes - slopes)
            offsets_ahead = next_offsets + further * (next_offsets - offsets)
            slopes, offsets, momentum = next_slopes, next_offsets, next_momentum

        return slopes, offsets


def _probability(score: Floats) -> Floats:
    return 1 / (1 + numpy.exp(-numpy.clip(score, -30, 30)))


@dataclass(frozen=True)
class _Test:
    accuracy: float
    found: float
    ranking: float
    add_from: float | None
    take_back_below: float | None


def _test(predicted: Floats, right_ones: NDArray[numpy.bool_], min_accuracy: float) -> _Test:
    """The lowest limit at which the tags added are accurate enough, and a lower one at which they would be right only
    half as often. One mistake more than counted is assumed, so that a few lucky hits are no proof."""
    order = numpy.argsort(-predicted, kind="stable")
    right = numpy.cumsum(right_ones[order])
    places = numpy.arange(len(order)) + 1
    ranking = float((right / places)[right_ones[order]].mean())  # the average precision
    accuracy = right / (places + 1)
    enough = numpy.flatnonzero(accuracy >= min_accuracy)
    if len(enough) == 0:
        best = int(accuracy.argmax())
        return _Test(float(accuracy[best]), float(right[best] / right[-1]), ranking, None, None)

    last = enough[-1]
    last_half = numpy.flatnonzero(accuracy >= min_accuracy / 2)[-1]
    return _Test(
        float(accuracy[last]),
        float(right[last] / right[-1]),
        ranking,
        float(predicted[order[last]]),
        float(predicted[order[last_half]]),
    )
