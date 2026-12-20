# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Learning a category's tags and applying what was learned, in the tagger process, from the fingerprints in its file.
NumPy is imported only here and in the learner."""

from collections.abc import Callable

import numpy
from numpy.typing import NDArray

from photobook_db.services.auto_tagging._fingerprints import Fingerprints, ModelChoice, Picture, StoredRule
from photobook_db.services.auto_tagging._learner import Floats, Indices, Rule, TagExamples, learn, scores
from photobook_db.services.auto_tagging._learning_requests import (
    ApplyRequest,
    ApplyResult,
    LearnRequest,
    LearnResult,
    TagItems,
    TagResult,
)
from photobook_db.services.auto_tagging._model_choice import (
    better_model,
    comparison_is_due,
    items_to_compare,
    rank_models,
)
from photobook_db.services.auto_tagging._models import MODELS


def learn_category(request: LearnRequest, store: Fingerprints) -> LearnResult:
    """Nothing is read for a category without a tag that has enough examples. Under Automatic the models are compared
    first, when due; the rules learned replace the category's rules in the file."""
    counts = numpy.array(request.human_tag_counts, numpy.int64)
    examples = {tag: _examples(items) for tag, items in request.tags.items()}
    model = request.model
    if model is None:
        choice, missing = _chosen_model(request, counts, examples, store)
        if choice is None:  # also while pictures must be read for the comparison
            return LearnResult(None, missing=missing)

        model = choice.model

    min_examples, min_accuracy = request.numbers[model]
    learnable = {tag: one for tag, one in examples.items() if len(one.yes) >= min_examples}
    key = MODELS[model].key
    if not learnable:
        store.save_rules(request.category, key, {})
        return LearnResult(model)

    missing_pictures = store.missing(key, request.pictures)
    if missing_pictures:
        return LearnResult(model, {model: missing_pictures})

    vectors = _matrix(store, key, request.pictures)
    tags = list(learnable)
    learned = learn(
        counts, dict(enumerate(learnable.values())), lambda places: vectors[places], min_accuracy / 100
    )
    result = LearnResult(model)
    rules: dict[str, StoredRule] = {}
    for index, tag in enumerate(tags):
        one, items = learned[index], learnable[tag]
        result.tags[tag] = TagResult(len(items.yes), one.accuracy, one.found, one.rule is not None)
        if one.rule is None:
            continue

        rules[tag] = _stored(one.rule)
        tag_scores = scores(vectors, one.rule)
        has_tag = numpy.zeros(len(request.pictures), bool)
        has_tag[numpy.concatenate([items.yes, items.removed, items.automatic])] = True
        result.add[tag] = numpy.flatnonzero((tag_scores >= one.rule.add_from) & ~has_tag).tolist()
        result.take_back[tag] = items.automatic[tag_scores[items.automatic] < one.rule.take_back_below].tolist()

    store.save_rules(request.category, key, rules)
    return result


def apply_rules(request: ApplyRequest, store: Fingerprints) -> ApplyResult:
    """With the category's rules of its last learning; none if it learned nothing yet. A picture without a fingerprint
    by the model gets none either: the server sends only those it has read."""
    key = MODELS[request.model].key
    rules = store.rules(request.category, key)
    add: list[list[str]] = [[] for _ in request.pictures]
    take_back: list[list[str]] = [[] for _ in request.pictures]
    found = store.vectors(key, request.pictures) if rules else {}
    places = [place for place, picture in enumerate(request.pictures) if picture in found]
    if not places:
        return ApplyResult(add, take_back)

    vectors = _stacked(found, [request.pictures[place] for place in places])
    for tag, stored in rules.items():
        rule = Rule(numpy.frombuffer(stored.weights, "<f4"), stored.bias, stored.add_from, stored.take_back_below)
        for place, score in zip(places, scores(vectors, rule)):
            if score >= rule.add_from and tag not in request.tags[place]:
                add[place].append(tag)
            elif score < rule.take_back_below and tag in request.automatic[place]:
                take_back[place].append(tag)

    return ApplyResult(add, take_back)


def _chosen_model(
    request: LearnRequest, counts: NDArray[numpy.int64], examples: dict[str, TagExamples], store: Fingerprints
) -> tuple[ModelChoice | None, dict[str, list[Picture]]]:
    """The category's model, and the pictures to read with each model before the comparison can be made. The one
    chosen before stays until a comparison is due; None while no tag has the lowest number of examples."""
    before = store.model_choice(request.category)
    tagged = _tagged(counts)
    if before is not None and not comparison_is_due(tagged, before.tagged_items):
        return before, {}

    lowest = min(min_examples for min_examples, _percent in request.numbers.values())
    candidates = dict(enumerate(one for one in examples.values() if len(one.yes) >= lowest))
    if not candidates:
        return before, {}

    items = items_to_compare(counts, candidates)
    compared = [request.pictures[item] for item in items]
    missing = {name: pictures for name in MODELS if (pictures := store.missing(MODELS[name].key, compared))}
    if missing:
        return None, missing

    def loader(name: str) -> Callable[[Indices], Floats]:
        return lambda places: _matrix(store, MODELS[name].key, [request.pictures[place] for place in places])

    rankings = rank_models(items, counts, candidates, {name: loader(name) for name in MODELS})
    choice = ModelChoice(better_model(rankings, None if before is None else before.model), tagged, rankings)
    store.save_model_choice(request.category, choice)
    return choice, {}


def _examples(items: TagItems) -> TagExamples:
    return TagExamples(*(numpy.array(places, numpy.int64) for places in (items.yes, items.removed, items.automatic)))


def _tagged(counts: NDArray[numpy.int64]) -> int:
    return int((counts > 0).sum())


def _matrix(store: Fingerprints, key: str, pictures: list[Picture]) -> Floats:
    """In the pictures' order; each of them must have a fingerprint."""
    return _stacked(store.vectors(key, pictures), pictures)


def _stacked(found: dict[Picture, bytes], pictures: list[Picture]) -> Floats:
    return numpy.stack([numpy.frombuffer(found[picture], "<f2") for picture in pictures]).astype(numpy.float32)


def _stored(rule: Rule) -> StoredRule:
    return StoredRule(rule.weights.astype("<f4").tobytes(), rule.bias, rule.add_from, rule.take_back_below)
