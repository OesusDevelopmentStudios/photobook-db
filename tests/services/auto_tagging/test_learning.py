# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Learning a category's tags in the tagger process, from generated fingerprints: in the drawings model's, house shows
in the first number; the photos model's are noise."""

import sys
from dataclasses import replace
from pathlib import Path

import numpy
import pytest

from photobook_db.services.auto_tagging import Fingerprints, TaggerProcess
from photobook_db.services.auto_tagging._fingerprints import ModelChoice, Picture, StoredRule
from photobook_db.services.auto_tagging._learning import apply_rules, learn_category
from photobook_db.services.auto_tagging._learning_requests import ApplyRequest, ApplyResult, LearnRequest, TagItems

FAKE_TAGGER = Path(__file__).with_name("fake_tagger.py")
COUNT = 400
NUMBERS = {"drawings": (60, 90), "photos": (100, 90)}
rng = numpy.random.default_rng(7)
PICTURES = [Picture(f"{index:064x}", 0) for index in range(COUNT)]
SHOWS_HOUSE = rng.random(COUNT) < 0.4
UNTAGGED = {index for index in range(COUNT) if SHOWS_HOUSE[index] and index % 4 == 0}  # nobody tagged them yet
HOUSE = [index for index in range(COUNT) if SHOWS_HOUSE[index] and index not in UNTAGGED]
NOISE = sorted(rng.choice(sorted(set(range(COUNT)) - UNTAGGED), 100, replace=False).tolist())
FORGOTTEN = sorted(UNTAGGED)  # where the tagger should add house


def vectors(model: str, shows_house: numpy.ndarray = SHOWS_HOUSE) -> list[bytes]:
    """Fingerprints by the model, which tell the houses apart only for "drawings" and for "photos_too", the photos model
    as good as the drawings model."""
    seed = len(model.split("_")[0])  # the same numbers in every test
    noise = numpy.random.default_rng(seed).normal(0, 1, (len(shows_house), 16))
    if model in ("drawings", "photos_too"):
        noise[:, 0] += numpy.where(shows_house, 4, -4)

    return [row.astype("<f2").tobytes() for row in noise]


def house_scores(store: Fingerprints) -> tuple[numpy.ndarray, StoredRule]:
    """Of every picture, by the rule learned."""
    rule = store.rules("category:scraps", "drawings-1")["general:house"]
    matrix = numpy.stack([numpy.frombuffer(row, "<f2") for row in vectors("drawings")]).astype(numpy.float32)
    return matrix @ numpy.frombuffer(rule.weights, "<f4") + rule.bias, rule


@pytest.fixture
def store(tmp_path: Path) -> Fingerprints:
    prepared = Fingerprints(tmp_path / "autotag.sqlite3")
    prepared.prepare()
    return prepared


def save(store: Fingerprints, model: str, pictures: list[Picture] = PICTURES) -> None:
    key = {"drawings": "drawings-1", "photos": "photos-1", "photos_too": "photos-1"}[model]
    store.save(key, zip(pictures, vectors(model, SHOWS_HOUSE[: len(pictures)])))


def request(model: str | None = "drawings", **tags: TagItems) -> LearnRequest:
    """Every tagged item has one other human tag at least, of a kind not learned here."""
    tags = tags or {"general:house": TagItems(HOUSE, [], []), "general:noise": TagItems(NOISE, [], [])}
    counts = [0 if index in UNTAGGED else 1 + (index in HOUSE) + (index in NOISE) for index in range(COUNT)]
    return LearnRequest("category:scraps", model, NUMBERS, PICTURES, counts, tags)


# Learning


def test_learns_a_tag_the_fingerprints_show_and_adds_it_where_it_was_forgotten(store: Fingerprints) -> None:
    save(store, "drawings")

    result = learn_category(request(), store)

    assert result.model == "drawings"
    house, noise = result.tags["general:house"], result.tags["general:noise"]
    assert (house.ready, house.examples, noise.ready) == (True, len(HOUSE), False)
    assert house.accuracy >= 0.9
    added = set(result.add["general:house"])
    assert set(FORGOTTEN) <= added and not added & set(HOUSE)
    assert len(added - set(FORGOTTEN)) <= 0.1 * (len(added) + len(HOUSE)) + 1  # 90% right, the human examples too
    assert "general:noise" not in result.add


def test_never_adds_where_the_item_has_the_tag_in_any_way(store: Fingerprints) -> None:
    save(store, "drawings")
    blocked, automatic = FORGOTTEN[:5], FORGOTTEN[5:10]

    result = learn_category(request(**{"general:house": TagItems(HOUSE, blocked, automatic)}), store)

    added = set(result.add["general:house"])
    assert set(FORGOTTEN[10:]) <= added and not added & set(FORGOTTEN[:10] + HOUSE)


def test_takes_back_only_its_own_tags_below_the_lower_limit(store: Fingerprints) -> None:
    save(store, "drawings")
    learn_category(request(), store)
    scores, rule = house_scores(store)
    tagged_without = [index for index in range(COUNT) if index not in HOUSE and index not in UNTAGGED]
    between = [index for index in tagged_without if rule.take_back_below <= scores[index] < rule.add_from]
    below = [index for index in tagged_without if scores[index] < rule.take_back_below]
    automatic = sorted(between[:5] + below[:5])  # as if the tagger had given them house

    result = learn_category(request(**{"general:house": TagItems(HOUSE, [], automatic)}), store)

    scores, rule = house_scores(store)  # learned again, without them as examples
    assert any(rule.take_back_below <= scores[index] for index in automatic)  # else the test shows nothing
    expected = [index for index in automatic if scores[index] < rule.take_back_below]
    assert expected and result.take_back["general:house"] == expected


def test_a_tag_needs_the_models_number_of_examples(store: Fingerprints) -> None:
    save(store, "drawings")
    few = request(**{"general:house": TagItems(HOUSE[:59], [], [])})

    assert learn_category(few, store).tags == {}
    assert learn_category(replace(few, numbers={**NUMBERS, "drawings": (59, 90)}), store).tags != {}


def test_without_a_tag_with_enough_examples_nothing_is_read(store: Fingerprints) -> None:
    result = learn_category(request(**{"general:house": TagItems(HOUSE[:59], [], [])}), store)

    assert (result.model, result.missing, result.tags) == ("drawings", {}, {})


def test_asks_for_the_fingerprints_it_lacks(store: Fingerprints) -> None:
    save(store, "drawings", PICTURES[:300])

    result = learn_category(request(), store)

    assert result.missing == {"drawings": PICTURES[300:]}
    assert result.tags == {}


# Comparing the models


def test_under_automatic_it_compares_both_models_on_the_tagged_items_and_keeps_the_choice(store: Fingerprints) -> None:
    save(store, "drawings")
    first = learn_category(request(None), store)
    assert first.model is None
    assert set(first.missing) == {"photos"}  # the tagged items it compares on
    save(store, "photos")

    compared = learn_category(request(None), store)
    choice = store.model_choice("category:scraps")
    again = learn_category(request(None), store)

    assert compared.model == "drawings"
    assert choice.rankings["drawings"] > choice.rankings["photos"]
    assert compared.tags["general:house"].ready
    assert again.model == "drawings"
    assert store.model_choice("category:scraps") == choice  # not compared again


def test_compares_again_when_the_tagged_items_have_doubled(store: Fingerprints) -> None:
    save(store, "drawings")
    save(store, "photos")
    half = request(None)
    counts = [count if index < COUNT // 2 else 0 for index, count in enumerate(half.human_tag_counts)]
    half = replace(half, human_tag_counts=counts)
    learn_category(half, store)
    compared_at = store.model_choice("category:scraps").tagged_items

    learn_category(request(None), store)

    assert store.model_choice("category:scraps").tagged_items > compared_at  # compared again, now


def test_under_automatic_the_lowest_number_of_examples_makes_the_first_comparison_due(store: Fingerprints) -> None:
    save(store, "drawings")

    result = learn_category(request(None, **{"general:house": TagItems(HOUSE[:60], [], [])}), store)

    assert set(result.missing) == {"photos"}  # 60 is the drawings model's number, under the photos model's 100


def test_the_current_model_stays_if_the_other_is_not_clearly_better(store: Fingerprints) -> None:
    save(store, "drawings")
    save(store, "photos_too")  # as good: else the faster one would be chosen
    store.save_model_choice("category:scraps", ModelChoice("drawings", 1, {}))  # compared when one item was tagged

    result = learn_category(request(None), store)

    rankings = store.model_choice("category:scraps").rankings
    assert rankings["drawings"] == pytest.approx(rankings["photos"], abs=0.02)
    assert result.model == "drawings"


def test_under_automatic_nothing_is_compared_before_a_tag_has_the_lowest_number_of_examples(
    store: Fingerprints,
) -> None:
    result = learn_category(request(None, **{"general:house": TagItems(HOUSE[:59], [], [])}), store)

    assert (result.model, result.missing) == (None, {})


# Applying the rules


def apply(
    store: Fingerprints, pictures: list[Picture], tags: list[list[str]], automatic: list[list[str]]
) -> ApplyResult:
    return apply_rules(ApplyRequest("category:scraps", "drawings", pictures, tags, automatic), store)


def test_new_pictures_get_the_learned_tags_without_learning_again(store: Fingerprints) -> None:
    save(store, "drawings")
    learn_category(request(), store)
    has, lacks = (
        next(index for index in range(COUNT) if bool(SHOWS_HOUSE[index]) == shows) for shows in (True, False)
    )
    pictures = [PICTURES[has], PICTURES[lacks], PICTURES[has], PICTURES[lacks], PICTURES[lacks]]  # the last: a human's
    tags = [[], [], ["general:house"], ["general:house"], ["general:house"]]

    result = apply(store, pictures, tags, [[], [], [], ["general:house"], []])

    assert (result.add, result.take_back) == ([["general:house"], [], [], [], []], [[], [], [], ["general:house"], []])


def test_applied_rules_have_the_same_two_limits(store: Fingerprints) -> None:
    save(store, "drawings")
    learn_category(request(), store)
    scores, rule = house_scores(store)
    between = [index for index in range(COUNT) if rule.take_back_below <= scores[index] < rule.add_from][:5]
    assert between

    result = apply(store, [PICTURES[index] for index in between], [["general:house"]] * 5, [["general:house"]] * 5)

    assert result.take_back == [[]] * len(between)


def test_apply_knows_no_rules_before_learning_and_tags_no_picture_it_has_not_read(store: Fingerprints) -> None:
    save(store, "drawings")
    assert apply(store, PICTURES[:2], [[], []], [[], []]).add == [[], []]
    learn_category(request(), store)
    first, second = [PICTURES[index] for index in range(COUNT) if SHOWS_HOUSE[index]][:2]
    store.remove_others([picture.sha256 for picture in PICTURES if picture != second])  # its fingerprint is gone

    result = apply(store, [first, second], [[], []], [[], []])

    assert result.add == [["general:house"], []]


def test_a_tag_that_is_no_longer_ready_loses_its_rule(store: Fingerprints) -> None:
    save(store, "drawings")
    learn_category(request(), store)

    learn_category(request(**{"general:house": TagItems(HOUSE[:59], [], [])}), store)

    assert store.rules("category:scraps", "drawings-1") == {}


# Through the process


def test_the_process_learns_and_applies_as_asked(store: Fingerprints, tmp_path: Path) -> None:
    save(store, "drawings")
    tagger = TaggerProcess([sys.executable, str(FAKE_TAGGER), str(tmp_path / "autotag.sqlite3")])
    try:
        learned = tagger.learn(request())
        applied = tagger.apply(ApplyRequest("category:scraps", "drawings", PICTURES[:4], [[]] * 4, [[]] * 4))
    finally:
        tagger.stop()

    assert learned.tags["general:house"].ready
    assert applied.add == [["general:house"] if SHOWS_HOUSE[index] else [] for index in range(4)]
