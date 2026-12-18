# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Which picture model suits a category, found out on its own items, whatever it is called and holds."""

from collections.abc import Callable, Mapping

import numpy

from photobook_db.services.auto_tagging._learner import Floats, Indices, TagExamples, learn
from photobook_db.services.auto_tagging._models import MODELS

COMPARED_ITEMS = 1500  # both models read so many
_EXAMPLES_PER_TAG = 60
_CLEAR_GAIN = 0.02  # in the mean ranking: less may be chance, and a slower model must be worth its time
_GROWTH = 2  # compared again once so many times as many items have human tags


def items_to_compare(human_tag_counts: Indices, tags: Mapping[int, TagExamples]) -> Indices:
    """Some examples of each tag, spread over all of them and the rarest tags' first, then a random choice of the other
    items with human tags; in the items' order."""
    taken = numpy.zeros(len(human_tag_counts), bool)
    for examples in sorted(tags.values(), key=lambda one: len(one.yes)):
        spread = numpy.linspace(0, len(examples.yes) - 1, min(_EXAMPLES_PER_TAG, len(examples.yes))).astype(int)
        with_these = taken.copy()
        with_these[examples.yes[spread]] = True
        if with_these.sum() > COMPARED_ITEMS // 2:
            break

        taken = with_these

    others = numpy.flatnonzero((human_tag_counts > 0) & ~taken)
    room = min(COMPARED_ITEMS - int(taken.sum()), len(others))
    taken[numpy.random.default_rng(0).choice(others, room, replace=False)] = True
    return numpy.flatnonzero(taken)


def rank_models(
    items: Indices,
    human_tag_counts: Indices,
    tags: Mapping[int, TagExamples],
    load: Mapping[str, Callable[[Indices], Floats]],
) -> dict[str, float]:
    """How well each model's fingerprints tell the tags apart, from 0 to 1. items: from items_to_compare(); load: by
    the model's name, the fingerprints of some of the category's items."""
    here = {key: _among(items, examples) for key, examples in tags.items()}
    here = {key: examples for key, examples in here.items() if len(examples.yes) > 0}
    rankings: dict[str, float] = {}
    for name, load_vectors in load.items():
        learned = learn(
            human_tag_counts[items], here, lambda places, read=load_vectors: read(items[places]), min_accuracy=1
        )
        rankings[name] = float(numpy.mean([tag.ranking for tag in learned.values()]))

    return rankings


def better_model(rankings: Mapping[str, float], current: str | None = None) -> str:
    """The best one; the fastest of those about as good. The current one stays unless another is clearly better, as
    another means reading every picture again."""
    best = max(rankings.values())
    if current is not None and rankings[current] >= best - _CLEAR_GAIN:
        return current

    good = [name for name, ranking in rankings.items() if ranking >= best - _CLEAR_GAIN]
    return min(good, key=lambda name: MODELS[name].effort)


def comparison_is_due(tagged_items: int, tagged_items_then: int | None) -> bool:
    """tagged_items_then: at the last comparison; None before the first."""
    return tagged_items_then is None or tagged_items >= _GROWTH * tagged_items_then


def _among(items: Indices, examples: TagExamples) -> TagExamples:
    """With places in `items` instead of the category's items."""
    yes, removed, automatic = (
        numpy.flatnonzero(numpy.isin(items, group)) for group in (examples.yes, examples.removed, examples.automatic)
    )
    return TagExamples(yes, removed, automatic)
