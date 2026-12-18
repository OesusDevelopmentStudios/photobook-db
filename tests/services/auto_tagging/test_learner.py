# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Learning from made-up fingerprints: items of a few kinds, the more alike within a kind the clearer."""

import tracemalloc

import numpy
import pytest

from photobook_db.services.auto_tagging import _learner
from photobook_db.services.auto_tagging._learner import LearnedTag, TagExamples, learn, scores

NONE = numpy.array([], numpy.int64)
HOUSE, TREE, LUCK = 1, 2, 3


class Library:
    """Items each of one kind (0, 1, 2 …), with fingerprints around their kind's."""

    def __init__(self, size: int, kinds: int = 4, clearness: float = 0.6, dimensions: int = 32) -> None:
        random = numpy.random.default_rng(7)
        self.kinds = random.integers(0, kinds, size)
        centers = random.normal(size=(kinds, dimensions))
        self.vectors = (centers[self.kinds] * clearness + random.normal(size=(size, dimensions))).astype(numpy.float32)
        self.tag_counts = numpy.full(size, 2)

    def of_kind(self, kind: int, share: float = 1.0) -> numpy.ndarray:
        items = numpy.flatnonzero(self.kinds == kind)
        return items[numpy.random.default_rng(kind).random(len(items)) < share]

    def learn(self, tags: dict[int, TagExamples], min_accuracy: float = 0.9) -> dict[int, LearnedTag]:
        return learn(self.tag_counts, tags, lambda items: self.vectors[items], min_accuracy)

    def would_get(self, learned: LearnedTag) -> numpy.ndarray:
        assert learned.rule is not None
        return numpy.flatnonzero(scores(self.vectors, learned.rule) >= learned.rule.add_from)


def examples(yes: numpy.ndarray, removed: numpy.ndarray = NONE, automatic: numpy.ndarray = NONE) -> TagExamples:
    return TagExamples(yes, removed, automatic)


def test_learns_a_tag_and_keeps_its_promise_on_new_items() -> None:
    library = Library(6000)
    known, new = numpy.arange(3000), numpy.arange(3000, 6000)
    house = library.of_kind(0)

    learned = learn(
        library.tag_counts[known], {HOUSE: examples(house[house < 3000])}, lambda items: library.vectors[items], 0.9
    )[HOUSE]

    assert learned.accuracy >= 0.9
    added = numpy.intersect1d(library.would_get(learned), new)
    assert numpy.isin(added, house).mean() > 0.87
    assert numpy.isin(added, house).sum() / (house >= 3000).sum() == pytest.approx(learned.found, abs=0.05)


def test_a_tag_that_shows_in_no_picture_is_not_used() -> None:
    library = Library(3000)
    anywhere = numpy.sort(numpy.random.default_rng(1).choice(3000, 100, replace=False))

    learned = library.learn({HOUSE: examples(library.of_kind(0)), LUCK: examples(anywhere)})

    assert learned[HOUSE].rule is not None
    assert learned[LUCK].rule is None
    assert learned[LUCK].accuracy < 0.5


def test_a_higher_accuracy_adds_fewer_tags() -> None:
    library = Library(3000, clearness=0.4)
    tags = {HOUSE: examples(library.of_kind(0))}

    lenient, strict = library.learn(tags, 0.7)[HOUSE], library.learn(tags, 0.95)[HOUSE]

    assert lenient.accuracy < strict.accuracy
    assert len(library.would_get(strict)) < len(library.would_get(lenient))


def test_a_tag_is_taken_back_only_well_below_where_it_is_added() -> None:
    library = Library(3000, clearness=0.4)

    rule = library.learn({HOUSE: examples(library.of_kind(0))})[HOUSE].rule

    assert rule is not None
    in_between = scores(library.vectors, rule)
    in_between = (in_between < rule.add_from) & (in_between >= rule.take_back_below)
    assert 50 < in_between.sum() < 2000  # neither added nor taken back


def test_forgotten_tags_make_it_careful_not_wrong() -> None:
    library = Library(3000, clearness=1.5)
    library.tag_counts[:] = 1

    [learned] = library.learn({HOUSE: examples(library.of_kind(0, share=0.6))}).values()

    assert learned.rule is None
    assert learned.accuracy == pytest.approx(0.6, abs=0.15)


def test_its_own_tags_change_nothing() -> None:
    """Humans tagged 60 of 100 houses, the tagger the rest. Learning again gives what learning without them gave: else
    it would feed on its own tags."""
    library = Library(3000, clearness=1.5)
    house = library.of_kind(0)
    by_humans = library.of_kind(0, share=0.6)
    by_the_tagger = numpy.setdiff1d(house, by_humans)

    without = library.learn({HOUSE: examples(by_humans)}, 0.6)[HOUSE]
    again = library.learn({HOUSE: examples(by_humans, automatic=by_the_tagger)}, 0.6)[HOUSE]

    assert without.rule is not None and again.rule is not None
    assert (again.accuracy, again.found, again.ranking) == (without.accuracy, without.found, without.ranking)
    assert (again.rule.add_from, again.rule.take_back_below) == (without.rule.add_from, without.rule.take_back_below)


def test_how_much_each_item_teaches() -> None:
    chosen = numpy.array([0, 1, 2, 4, 5])
    tag = TagExamples(yes=numpy.array([0]), removed=numpy.array([1]), automatic=numpy.array([2, 3]))
    tag_counts = numpy.array([1, 1, 2, 2, 1, 2])

    answers, weights = _learner._answers([tag], chosen, tag_counts)

    assert answers[:, 0].tolist() == [1, 0, 0, 0, 0]
    # A human's yes, a removal, the tagger's own (as without it: two human tags), one with few tags, one with more
    assert weights[:, 0].tolist() == pytest.approx([1, _learner.SURE_NO_WEIGHT, 1, _learner.WEAK_NO_WEIGHT, 1])


def test_a_removed_tag_counts_more_than_a_missing_one() -> None:
    library = Library(2000, kinds=2, clearness=0.3)
    house, other = library.of_kind(0), library.of_kind(1)
    removed = other[:200]

    without = library.learn({HOUSE: examples(house)}, 0.6)[HOUSE]
    with_removals = library.learn({HOUSE: examples(house, removed=removed)}, 0.6)[HOUSE]

    assert without.rule is not None and with_removals.rule is not None
    assert scores(library.vectors[removed], with_removals.rule).mean() < scores(
        library.vectors[removed], without.rule
    ).mean()


def test_pictures_taken_together_are_no_proof() -> None:
    """Eighty series of 25 pictures that are nearly the same; four series have the tag, for a reason none shows. From
    one picture of a series the others are easy to tell, but not those of a new one."""
    random = numpy.random.default_rng(5)
    library = Library(2000, dimensions=64)
    library.vectors = (random.normal(size=(80, 64)).repeat(25, axis=0) + random.normal(size=(2000, 64)) * 0.1).astype(
        numpy.float32
    )
    tagged = numpy.concatenate([numpy.arange(25) + 25 * series for series in (7, 23, 41, 66)])

    learned = library.learn({LUCK: examples(tagged)})[LUCK]

    assert learned.rule is None


def test_what_it_learned_by_heart_is_no_proof() -> None:
    """More numbers per picture than pictures: any choice of them can be learned by heart."""
    library = Library(300, dimensions=600)
    anywhere = numpy.sort(numpy.random.default_rng(1).choice(300, 100, replace=False))

    learned = library.learn({LUCK: examples(anywhere)}, min_accuracy=0.8)[LUCK]

    assert learned.rule is None


@pytest.mark.parametrize(("hits", "accurate"), [(8, False), (9, True)])
def test_a_few_lucky_hits_are_no_proof(hits: int, accurate: bool) -> None:
    """The best items are all right, the next hundred wrong: nine of ten, with one mistake more than seen."""
    right = numpy.arange(hits + 100) < hits

    test = _learner._test(numpy.arange(hits + 100, 0, -1).astype(numpy.float32), right, 0.9)

    assert (test.add_from is not None) is accurate


def test_items_nobody_tagged_are_left_out() -> None:
    library = Library(3000)
    house = library.of_kind(0)
    library.tag_counts[:] = 0
    library.tag_counts[:1000] = 2

    learned = library.learn({HOUSE: examples(house[house < 1000])})[HOUSE]

    assert learned.rule is not None  # the 500 houses nobody tagged are not taken for mistakes
    assert (library.would_get(learned) >= 1000).sum() > 300


def test_the_same_input_gives_the_same_rules() -> None:
    library = Library(1000)
    tags = {HOUSE: examples(library.of_kind(0)), TREE: examples(library.of_kind(1))}

    first, second = library.learn(tags), library.learn(tags)

    for key in tags:
        assert first[key].rule is not None and second[key].rule is not None
        assert (first[key].rule.weights == second[key].rule.weights).all()
        assert first[key].rule.add_from == second[key].rule.add_from


@pytest.mark.parametrize("size", [5, 60, 61])
def test_small_categories_are_no_problem(size: int) -> None:
    library = Library(size, kinds=1)

    learned = library.learn({HOUSE: examples(numpy.arange(size))})

    assert set(learned) == {HOUSE}
    assert library.learn({}) == {}


def test_a_huge_category_stays_within_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """200,000 items, of which it learns from 4,000 here; a rare tag among them and one on every other item."""
    monkeypatch.setattr(_learner, "MAX_LEARNED_ITEMS", 4000)
    size = 200_000
    random = numpy.random.default_rng(3)
    rare = numpy.sort(random.choice(size, 80, replace=False))
    common = numpy.flatnonzero(random.random(size) < 0.5)
    loaded: list[int] = []

    def load(items: numpy.ndarray) -> numpy.ndarray:
        """Made when asked for, as a library's fingerprints are read from their file."""
        loaded.append(len(items))
        vectors = numpy.random.default_rng(int(items[0])).normal(size=(len(items), 64)).astype(numpy.float32)
        vectors[numpy.isin(items, rare), 0] += 12
        vectors[numpy.isin(items, common), 1] += 8
        return vectors

    tracemalloc.start()
    learned = learn(numpy.full(size, 2), {HOUSE: examples(rare), TREE: examples(common)}, load, 0.9)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()

    assert loaded == [4000] + [10_000] * 20  # learned from some, tested on all
    assert peak < 80_000_000
    assert learned[HOUSE].rule is not None and learned[TREE].rule is not None
    assert learned[HOUSE].found > 0.8


def test_a_choice_of_items_does_not_hide_mistakes(monkeypatch: pytest.MonkeyPatch) -> None:
    """All items of a tag are chosen but few of the others that look like them: it must not seem accurate."""
    library = Library(40_000, kinds=50, clearness=3)
    monkeypatch.setattr(_learner, "MAX_LEARNED_ITEMS", 2000)
    alike = library.of_kind(0)  # all look the same, but only some have the tag

    learned = library.learn({LUCK: examples(alike[:200])})[LUCK]

    assert learned.rule is None
    assert learned.accuracy < 0.5
