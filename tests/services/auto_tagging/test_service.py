# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The auto tagging thread, one step at a time, with a clock of the test's own and a stand-in for the tagger process.
The media, tags and settings are real."""

import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from photobook_db.services.auto_tagging import AutoTagging, CategoryState, Fingerprints, HardwareCheck, Suitability
from photobook_db.services.auto_tagging import _service
from photobook_db.services.auto_tagging._availability import GIB, Machine
from photobook_db.services.auto_tagging._fingerprints import ModelChoice, Picture, StoredRule
from photobook_db.services.auto_tagging._learning_requests import (
    ApplyRequest,
    ApplyResult,
    LearnRequest,
    LearnResult,
    TagResult,
)
from photobook_db.services.auto_tagging._models import MODELS
from photobook_db.services.auto_tagging._service import (
    LEARN_AFTER_CHANGES_SECONDS,
    LEARN_AT_MOST_EVERY_SECONDS,
    RETRY_AFTER_FAILURE_SECONDS,
    TooFewExamples,
)
from photobook_db.services.auto_tagging._tagger_process import TaggerFailed
from photobook_db.services.media import AutomaticChanges
from photobook_db.services.tags import TagName

from ..media.origins_library import TAGGED, Library
from .settings_changes import change_cores, change_numbers

SUITABLE = HardwareCheck(Suitability.SUITABLE, Machine("x86_64", True, 4, 4 * GIB, GIB), {}, [])
READY = TagResult(80, 0.95, 0.5, True)


class FakeTagger:
    """Keeps what it reads in the fingerprints file, as the process does; learns and applies as the test says; may
    fail."""

    def __init__(self, store: Fingerprints) -> None:
        self.store = store
        self.read_requests: list[tuple[str, int]] = []
        self.learn_requests: list[LearnRequest] = []
        self.unreadable: set[str] = set()  # sha256
        self.learned: Callable[[LearnRequest], LearnResult] = lambda request: LearnResult(request.model)
        self.applied: Callable[[ApplyRequest], ApplyResult] = lambda request: ApplyResult(
            [[] for _ in request.pictures], [[] for _ in request.pictures]
        )
        self.duplicate_searches = 0
        self.fails = False
        self.stopped = False
        self.automatic = "drawings"  # the model it would choose under Automatic

    def fingerprint(self, model: str, pictures: list[tuple[Picture, Path]]) -> set[str]:
        if self.fails:
            raise TaggerFailed("the test broke it")

        assert all(path.is_file() for _picture, path in pictures)
        self.read_requests.append((model, len(pictures)))
        failed = {picture.sha256 for picture, _path in pictures if picture.sha256 in self.unreadable}
        save(self.store, model, [picture for picture, _path in pictures if picture.sha256 not in failed])
        return failed

    def learn(self, request: LearnRequest) -> LearnResult:
        self.learn_requests.append(request)
        model = request.model or self.automatic
        missing = self.store.missing(MODELS[model].key, request.pictures)
        return LearnResult(request.model, missing={model: missing}) if missing else self.learned(request)

    def apply(self, request: ApplyRequest) -> ApplyResult:
        assert not self.store.missing(MODELS[request.model].key, request.pictures)  # the server sends what it read
        return self.applied(request)

    def find_duplicates(self) -> int:
        if self.fails:
            raise TaggerFailed("the test broke it")

        self.duplicate_searches += 1
        return 0

    def end_if_idle(self) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True


def save(store: Fingerprints, model: str, pictures: list[Picture]) -> None:
    store.save(MODELS[model].key, [(picture, b"fingerprint") for picture in pictures])


def read(store: Fingerprints, model: str, pictures: list[Picture]) -> set[Picture]:
    """Those of them with a fingerprint by the model."""
    return set(pictures) - set(store.missing(MODELS[model].key, pictures))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Setup:
    def __init__(self, library: Library, tmp_path: Path) -> None:
        self.library = library
        self.clock = Clock()
        self.hardware: HardwareCheck | None = SUITABLE
        tmp_path.mkdir()
        self.fingerprints = Fingerprints(tmp_path / "autotag.sqlite3")
        self.fingerprints.prepare()
        self.tagger = FakeTagger(self.fingerprints)
        self.started_with: list[int] = []  # the cores of each tagger started
        self.relayouts: list[list[int]] = []  # the media of each relayout started
        self.auto_tagging = AutoTagging(
            library.auto_tagging,
            library.media,
            library.access,
            library.previews,
            library.storage,
            library.tags,
            self.fingerprints,
            self.start_tagger,
            lambda: self.hardware,
            self.relayouts.append,
            self.clock,
        )

    def start_tagger(self, cores: int) -> FakeTagger:
        self.started_with.append(cores)
        self.tagger.stopped = False
        return self.tagger

    def turn_on(self, mode: str = "tagging", model: str | None = "drawings", skip: tuple[str, ...] = ()) -> None:
        self.library.auto_tagging.change_category(TAGGED, mode, model, list(skip), ["rating:*"])

    def run(self) -> int:
        """Until there is nothing more to do; gives the steps."""
        steps = 0
        while self.auto_tagging.step():
            steps += 1
            assert steps < 100

        return steps


@pytest.fixture
def setup(library: Library, tmp_path: Path) -> Setup:
    return Setup(library, tmp_path / "tagger")


def adding(tag: str, *places: int) -> Callable[[LearnRequest], LearnResult]:
    """Learns the tag, to be added to those items of the request."""
    return lambda request: LearnResult(
        request.model, tags={tag: READY}, add={tag: list(places)}, take_back={tag: []}
    )


def applying(tag: str) -> Callable[[ApplyRequest], ApplyResult]:
    """Adds the tag to every picture."""
    return lambda request: ApplyResult([[tag] for _ in request.pictures], [[] for _ in request.pictures])


# When it works


@pytest.mark.parametrize(
    "stopping",
    [
        lambda setup: setup.library.auto_tagging.turn(False),
        lambda setup: setattr(setup, "hardware", None),  # still checking
        lambda setup: setattr(setup, "hardware", HardwareCheck(Suitability.NOT_POSSIBLE, SUITABLE.machine, {}, [])),
    ],
)
def test_nothing_is_done_while_it_is_off_or_cannot_run(setup: Setup, stopping: Callable[[Setup], None]) -> None:
    setup.library.add_media("red", ("general:house",))
    setup.turn_on()
    stopping(setup)

    assert setup.run() == 0
    assert (setup.tagger.learn_requests, setup.started_with) == ([], [])


def test_a_category_that_is_off_is_left_alone(setup: Setup) -> None:
    setup.library.add_media("red", ("general:house",))

    assert setup.run() == 0
    assert setup.started_with == []  # no tagger process without work


def test_a_failure_pauses_everything_for_a_while(setup: Setup) -> None:
    setup.library.add_media("red", ("general:house",))
    setup.turn_on()
    setup.tagger.fails = True

    assert not setup.auto_tagging.step()
    setup.tagger.fails = False
    setup.clock.now += RETRY_AFTER_FAILURE_SECONDS - 1
    assert setup.run() == 0

    setup.clock.now += 1
    assert setup.run() > 0


# Learning


def test_reads_what_it_lacks_in_small_parts_then_learns(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_service, "READ_AT_ONCE", 2)
    monkeypatch.setattr(_service, "READ_IN_ONE_STEP", 4)
    items = [setup.library.add_media(f"#{index * 40:02x}4080", ("general:house",)).id for index in range(6)]
    setup.turn_on()

    assert setup.auto_tagging.step()  # reads the first part
    assert setup.tagger.read_requests == [("drawings", 2), ("drawings", 2)]
    assert setup.auto_tagging.state(TAGGED).unread == 2

    setup.run()

    pictures = [Picture(item.sha256, 0) for item in setup.library.media.tagging_items(TAGGED)]
    assert len(read(setup.fingerprints, "drawings", pictures)) == len(items)
    state = setup.auto_tagging.state(TAGGED)
    assert (state.pictures, state.unread, state.learned_at) == (len(items), 0, setup.clock.now)


def reading_five(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> list[Picture]:
    """Two of them at each step; after the first step."""
    monkeypatch.setattr(_service, "READ_IN_ONE_STEP", 2)
    items = [setup.library.add_media(f"#{index * 40:02x}4080", ("general:house",)) for index in range(5)]
    setup.turn_on()
    setup.auto_tagging.step()
    return [Picture(item.sha256, 0) for item in items]


def test_while_it_reads_it_does_not_ask_the_tagger_again(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    reading_five(setup, monkeypatch)
    unread = [setup.auto_tagging.state(TAGGED).unread]

    for _ in range(2):
        assert setup.auto_tagging.step()
        unread.append(setup.auto_tagging.state(TAGGED).unread)
    asked_while_reading = len(setup.tagger.learn_requests)
    setup.run()

    assert (unread, asked_while_reading) == ([3, 1, 0], 1)
    assert len(setup.tagger.learn_requests) == 2
    assert setup.auto_tagging.state(TAGGED).learned_at == setup.clock.now


def test_an_item_added_while_it_reads_is_read_before_it_learns(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    pictures = reading_five(setup, monkeypatch)

    added = setup.library.add_media(f"#{5 * 40:02x}4080", ("general:house",))
    setup.run()

    assert setup.tagger.learn_requests[-1].pictures == [*pictures, Picture(added.sha256, 0)]
    assert setup.auto_tagging.state(TAGGED).learned_at == setup.clock.now


def test_a_picture_read_meanwhile_is_not_read_again(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    pictures = reading_five(setup, monkeypatch)
    save(setup.fingerprints, "drawings", pictures[2:4])  # as when they were tagged as new items
    setup.tagger.read_requests.clear()

    setup.run()

    assert setup.tagger.read_requests == [("drawings", 1)]


def test_a_settings_change_while_it_reads_asks_the_tagger_again(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    reading_five(setup, monkeypatch)

    setup.turn_on(model="photos")
    setup.auto_tagging.step()

    assert [request.model for request in setup.tagger.learn_requests] == ["drawings", "photos"]
    assert setup.tagger.read_requests[-1] == ("photos", 2)


def test_each_model_reads_only_the_pictures_asked_of_it(setup: Setup) -> None:
    for colour in ("red", "blue", "green"):
        setup.library.add_media(colour, ("general:house",))
    setup.turn_on(model=None)
    setup.tagger.learn = lambda request: LearnResult(
        None, missing={"drawings": request.pictures[:1], "photos": request.pictures[1:]}
    )

    setup.auto_tagging.step()

    assert sorted(setup.tagger.read_requests) == [("drawings", 1), ("photos", 2)]


def test_tagging_adds_what_it_learned_and_takes_back_its_own(setup: Setup) -> None:
    lacks = setup.library.add_media("red", ("general:summer",)).id
    has = setup.library.add_media("blue", ("general:summer", "general:house")).id
    setup.library.give(has, "auto", "general:house")
    setup.turn_on()
    setup.tagger.learned = lambda request: LearnResult(
        "drawings", tags={"general:house": READY}, add={"general:house": [0]}, take_back={"general:house": [1]}
    )

    setup.run()

    assert setup.library.origins(lacks) == {"general:house": "auto", "general:summer": "user"}
    assert setup.library.origins(has) == {"general:summer": "user"}
    assert setup.auto_tagging.state(TAGGED).additions == {"general:house": 1}


def test_what_it_added_is_counted_also_after_it_learned_again(setup: Setup) -> None:
    items = [setup.library.add_media(colour, ("general:summer",)).id for colour in ("red", "blue")]
    setup.library.add_media("green", ("general:house",))
    setup.turn_on()
    setup.tagger.learned = adding("general:house", 0, 1)
    setup.run()
    assert setup.auto_tagging.automatic_tag_counts(TAGGED) == {"general:house": 2}
    setup.library.give(items[0], "kept", "general:house")

    setup.tagger.learned = adding("general:house")  # every item has it now
    setup.turn_on(skip=("general:sketch",))
    setup.run()

    assert setup.auto_tagging.state(TAGGED).additions == {"general:house": 0}
    assert setup.auto_tagging.automatic_tag_counts(TAGGED) == {"general:house": 1}


def test_learning_only_shows_what_it_would_add(setup: Setup) -> None:
    item = setup.library.add_media("red", ("general:summer",)).id
    setup.turn_on("learning")
    setup.tagger.learned = adding("general:house", 0)

    setup.run()

    assert setup.library.origins(item) == {"general:summer": "user"}
    state = setup.auto_tagging.state(TAGGED)
    assert (state.tags, state.additions) == ({"general:house": READY}, {"general:house": 1})


def test_asks_to_learn_the_tags_of_the_learned_kinds_from_its_items(setup: Setup) -> None:
    library = setup.library
    change_numbers(library.auto_tagging, "drawings", 20, 90)
    library.tags.create_namespace("place", single_value=True)
    library.storage.set_path_template("{category}/{place}")
    skipped = library.add_media("white", ("general:sketch",)).id
    items = [
        library.add_media(f"#{index * 9:02x}6060", (
            "general:house", "album:trip", "author:sample_artist", "place:coast", "character:hero@sample_studio",
            "rating:public",
        )).id
        for index in range(20)
    ]
    library.give(items[0], "auto", "general:house")
    library.add_media("black", ("general:house",))
    library.add_media("grey", ("general:house",))
    library.change(items[-1], remove=("general:house",))  # blocks nothing: a human's tag
    few = library.add_media("green", ("general:kid",)).id
    never = ["character:*", "rating:*"]
    library.auto_tagging.change_category(TAGGED, "learning", "drawings", ["general:sketch"], never)
    save(setup.fingerprints, "drawings", [Picture(item.sha256, 0) for item in library.media.tagging_items(TAGGED)])

    setup.run()

    [request] = setup.tagger.learn_requests
    looked_at = [item for item in library.media.tagging_items(TAGGED) if item.id != skipped]
    places = {item.id: place for place, item in enumerate(looked_at)}
    assert skipped not in places and few in places
    assert request.numbers == {"drawings": (20, 90), "photos": (100, 90)}
    assert list(request.tags) == ["general:house"]  # album, author, the path's, never added, rating, too few
    house = request.tags["general:house"]
    assert (house.automatic, house.removed) == ([places[items[0]]], [])
    assert len(house.yes) == 20  # 18 of the items, the black and the grey one
    assert request.human_tag_counts[places[items[1]]] == 1 and request.human_tag_counts[places[items[0]]] == 0
    assert request.human_tag_counts[places[few]] == 1


def test_a_tag_a_human_kept_teaches_as_a_humans_tag(setup: Setup) -> None:
    library = setup.library
    change_numbers(library.auto_tagging, "drawings", 20, 90)
    items = [library.add_media(f"#{index * 9:02x}6060", ("general:house",)).id for index in range(21)]
    library.give(items[0], "auto", "general:house")
    library.give(items[1], "kept", "general:house")
    setup.turn_on("learning")
    save(setup.fingerprints, "drawings", [Picture(item.sha256, 0) for item in library.media.tagging_items(TAGGED)])

    setup.run()

    [request] = setup.tagger.learn_requests
    house = request.tags["general:house"]
    assert (1 in house.yes, house.automatic, len(house.yes)) == (True, [0], 20)  # the kept one makes the 20
    assert request.human_tag_counts[:2] == [0, 1]


def test_blocked_tags_are_its_clear_noes(setup: Setup) -> None:
    library = setup.library
    change_numbers(library.auto_tagging, "drawings", 20, 90)
    items = [library.add_media(f"#{index * 9:02x}6060", ("general:house",)).id for index in range(21)]
    library.give(items[0], "auto", "general:house")
    library.change(items[0], remove=("general:house",))
    setup.turn_on("learning")
    save(setup.fingerprints, "drawings", [Picture(item.sha256, 0) for item in library.media.tagging_items(TAGGED)])

    setup.run()

    assert setup.tagger.learn_requests[0].tags["general:house"].removed == [0]


def test_a_picture_it_cannot_read_is_left_out(setup: Setup) -> None:
    unreadable = setup.library.add_media("red", ("general:house",))
    readable = setup.library.add_media("blue", ("general:house",))
    setup.tagger.unreadable = {unreadable.sha256}
    setup.turn_on()

    setup.run()

    assert setup.tagger.learn_requests[-1].pictures == [Picture(readable.sha256, 0)]


def test_a_missing_thumbnail_is_made_from_where_the_file_is_now(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    item = setup.library.add_media("red", ("general:house",))
    setup.library.previews.delete_thumbnails(item.sha256)
    media = setup.library.media
    read_before_it_moved = media.tagging_items
    monkeypatch.setattr(
        media,
        "tagging_items",
        lambda *arguments: [replace(one, storage_path="gone/red.jpg") for one in read_before_it_moved(*arguments)],
    )
    setup.turn_on()

    setup.run()

    assert setup.tagger.learn_requests[-1].pictures == [Picture(item.sha256, 0)]


# When it learns again


def learned_once(setup: Setup) -> int:
    """With house ready; it adds the tag to nothing yet."""
    item = setup.library.add_media("red", ("general:house",)).id
    setup.turn_on()
    setup.tagger.learned = adding("general:house")
    setup.run()
    setup.tagger.learn_requests.clear()
    return item


def test_a_human_tag_change_is_learned_10_minutes_after_the_last_but_once_an_hour(setup: Setup) -> None:
    item = learned_once(setup)
    setup.clock.now += LEARN_AT_MOST_EVERY_SECONDS - LEARN_AFTER_CHANGES_SECONDS - 60
    setup.library.change(item, add=("general:kid",))
    setup.run()  # notes the change
    setup.clock.now += LEARN_AFTER_CHANGES_SECONDS - 1
    assert setup.run() == 0  # not 10 minutes yet

    setup.clock.now += 1
    assert setup.run() == 0  # 10 minutes, but not an hour since it learned

    setup.clock.now += 60
    assert setup.run() > 0
    assert len(setup.tagger.learn_requests) == 1


def test_after_an_hour_it_still_waits_10_minutes_after_the_last_change(setup: Setup) -> None:
    item = learned_once(setup)
    setup.clock.now += 2 * LEARN_AT_MOST_EVERY_SECONDS
    setup.library.change(item, add=("general:kid",))
    setup.run()  # notes the change

    setup.clock.now += LEARN_AFTER_CHANGES_SECONDS - 1
    assert setup.run() == 0

    setup.clock.now += 1
    assert setup.run() > 0


def test_the_taggers_own_changes_do_not_make_it_learn_again(setup: Setup) -> None:
    learned_once(setup)
    lacks = setup.library.add_media("blue", ("general:summer",)).id
    setup.tagger.learned = adding("general:house", 1)
    change_numbers(setup.library.auto_tagging, "drawings", 60, 90)  # learns again at once, adding house
    setup.run()
    assert setup.library.origins(lacks)["general:house"] == "auto"
    setup.tagger.learn_requests.clear()

    setup.clock.now += 2 * LEARN_AT_MOST_EVERY_SECONDS
    setup.run()

    assert setup.tagger.learn_requests == []


def test_looks_for_duplicates_once_everything_is_read_and_learned(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    pictures = reading_five(setup, monkeypatch)
    learned: list[int] = []
    setup.tagger.learned = lambda request: learned.append(setup.tagger.duplicate_searches) or LearnResult("drawings")

    setup.run()

    assert read(setup.fingerprints, "drawings", pictures) == set(pictures)
    assert learned == [0]  # not before it had learned
    assert setup.tagger.duplicate_searches == 1


def test_looks_for_duplicates_again_10_minutes_after_the_last_new_picture_but_once_an_hour(setup: Setup) -> None:
    learned_once(setup)
    setup.clock.now += LEARN_AT_MOST_EVERY_SECONDS - LEARN_AFTER_CHANGES_SECONDS - 60
    setup.library.add_media("blue")
    setup.run()  # reads it
    assert setup.tagger.duplicate_searches == 1

    for seconds, searches in ((LEARN_AFTER_CHANGES_SECONDS, 1), (59, 1), (1, 2)):  # an hour is over only at the end
        setup.clock.now += seconds
        setup.run()
        assert setup.tagger.duplicate_searches == searches

    setup.clock.now += 2 * LEARN_AT_MOST_EVERY_SECONDS
    setup.run()
    assert setup.tagger.duplicate_searches == 2  # nothing new to compare


def test_looks_for_no_duplicates_while_every_category_is_off(setup: Setup) -> None:
    setup.library.add_media("red")
    setup.turn_on("off")

    assert setup.run() == 0
    assert setup.started_with == []


def test_a_failed_search_for_duplicates_is_tried_again_after_the_pause(setup: Setup) -> None:
    setup.library.add_media("red", ("general:house",))
    setup.turn_on()
    find_duplicates = setup.tagger.find_duplicates

    def failing() -> int:
        raise TaggerFailed("the test broke it")

    setup.tagger.find_duplicates = failing
    setup.run()
    setup.tagger.find_duplicates = find_duplicates
    assert setup.run() == 0

    setup.clock.now += RETRY_AFTER_FAILURE_SECONDS

    assert setup.run() == 1
    assert setup.tagger.duplicate_searches == 1


def test_a_settings_change_is_learned_at_once(setup: Setup) -> None:
    learned_once(setup)

    change_numbers(setup.library.auto_tagging, "drawings", 80, 90)

    assert setup.run() > 0
    assert setup.tagger.learn_requests[0].numbers["drawings"] == (80, 90)


def changing_once(
    answer: Callable[[LearnRequest], LearnResult], change: Callable[[], None]
) -> Callable[[LearnRequest], LearnResult]:
    """Answers so, but someone changes a setting while it works on the first request."""
    changes = [change]

    def answering(request: LearnRequest) -> LearnResult:
        if changes:
            changes.pop()()
        return answer(request)

    return answering


def test_a_category_turned_on_while_it_learns_gets_its_tags(setup: Setup) -> None:
    lacks = setup.library.add_media("red", ("general:summer",)).id
    setup.library.add_media("blue", ("general:house",))
    setup.turn_on("learning")
    setup.tagger.learned = changing_once(adding("general:house", 0), setup.turn_on)

    setup.run()

    assert setup.library.origins(lacks) == {"general:house": "auto", "general:summer": "user"}
    assert setup.auto_tagging.state(TAGGED).learned_at == setup.clock.now
    assert len(setup.tagger.learn_requests) == 3  # one of them asked for the pictures


def test_what_it_learned_with_settings_changed_meanwhile_is_not_added(setup: Setup) -> None:
    lacks = setup.library.add_media("red", ("general:summer",)).id
    setup.library.add_media("blue", ("general:house",))
    setup.turn_on()
    answers = [adding("general:house", 0), adding("general:house")]  # the changed settings leave the item alone
    setup.tagger.learned = changing_once(
        lambda request: answers.pop(0)(request), lambda: setup.turn_on(skip=("general:sketch",))
    )

    setup.run()

    assert answers == []
    assert setup.library.origins(lacks) == {"general:summer": "user"}


def test_a_model_changed_while_it_asks_for_pictures_reads_none_for_the_one_before(setup: Setup) -> None:
    setup.library.add_media("red", ("general:house",))
    setup.turn_on(model="drawings")
    setup.tagger.learn = changing_once(setup.tagger.learn, lambda: setup.turn_on(model="photos"))

    setup.run()

    assert setup.tagger.read_requests == [("photos", 1)]


def test_a_categorys_changed_terms_are_learned_at_once(setup: Setup) -> None:
    learned_once(setup)

    setup.turn_on(skip=("general:house",))

    assert setup.run() > 0
    assert setup.tagger.learn_requests[0].pictures == []


# New items


def test_a_new_item_gets_the_learned_tags_at_once(setup: Setup) -> None:
    learned_once(setup)
    setup.tagger.applied = applying("general:kid")
    setup.library.tags.create_tag(TagName("general", "kid"))

    new = setup.library.add_media("blue", ("general:summer",)).id
    setup.auto_tagging.step()

    assert setup.library.origins(new) == {"general:kid": "auto", "general:summer": "user"}


def test_more_new_items_than_it_reads_in_one_step_get_the_tags_a_part_in_each_step(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_service, "READ_IN_ONE_STEP", 2)
    learned_once(setup)
    setup.tagger.applied = applying("general:kid")
    setup.library.tags.create_tag(TagName("general", "kid"))
    new = [setup.library.add_media(f"#{number * 40:02x}2040", ("general:summer",)).id for number in range(5)]

    setup.auto_tagging.step()
    tagged_in_one_step = [setup.library.origins(item).get("general:kid") for item in new]
    setup.run()

    assert tagged_in_one_step == ["auto", "auto", None, None, None]
    assert [setup.library.origins(item).get("general:kid") for item in new] == ["auto"] * 5


def test_a_new_item_it_cannot_read_is_left_out(setup: Setup) -> None:
    learned_once(setup)
    setup.tagger.applied = applying("general:kid")
    setup.library.tags.create_tag(TagName("general", "kid"))
    unreadable = setup.library.add_media("blue", ("general:summer",))
    readable = setup.library.add_media("green", ("general:summer",)).id
    setup.tagger.unreadable = {unreadable.sha256}

    setup.run()

    assert setup.library.origins(unreadable.id) == {"general:summer": "user"}
    assert setup.library.origins(readable) == {"general:kid": "auto", "general:summer": "user"}


def test_an_item_with_a_new_file_is_read_again_and_tagged(setup: Setup) -> None:
    item = learned_once(setup)
    setup.tagger.applied = applying("general:kid")
    setup.library.tags.create_tag(TagName("general", "kid"))
    turned = setup.library.media.record_file_change(item, 8, 8, 100)  # as a saved rotation does
    setup.library.previews.create_thumbnails(setup.library.library_dir / turned.storage_path, turned.sha256, 1)

    setup.auto_tagging.step()

    assert read(setup.fingerprints, "drawings", [Picture(turned.sha256, 1)])
    assert setup.library.origins(item)["general:kid"] == "auto"


def test_a_new_item_read_before_is_not_read_again(setup: Setup) -> None:
    item = learned_once(setup)
    with setup.library.database.engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO deletion (id, user_id, created_at) VALUES (1, NULL, datetime('now'))")
        connection.exec_driver_sql(f"UPDATE media_item SET deletion_id = 1 WHERE id = {item}")
    setup.tagger.read_requests.clear()

    setup.library.deletions.undo_deletion(1)  # new to the tagger
    setup.auto_tagging.step()

    assert setup.tagger.read_requests == []


def test_a_tag_deleted_since_the_learning_is_not_made_again(setup: Setup) -> None:
    learned_once(setup)
    setup.tagger.applied = applying("general:gone")

    new = setup.library.add_media("blue", ("general:summer",)).id
    setup.auto_tagging.step()

    assert setup.library.origins(new) == {"general:summer": "user"}
    assert not setup.library.tags.tag_exists(TagName("general", "gone"))


def test_a_tag_renamed_while_it_learns_is_not_made_again(setup: Setup) -> None:
    library = setup.library
    library.add_media("red", ("general:house",))
    item = library.add_media("green", ("general:barn",)).id
    learned = adding("general:house", 1)

    def learning_while_renamed(request: LearnRequest) -> LearnResult:
        if library.tags.tag_exists(TagName("general", "house")):
            library.rename("general:house", "general:home")
        return learned(request)

    setup.tagger.learned = learning_while_renamed
    setup.turn_on()

    setup.run()

    assert library.origins(item) == {"general:barn": "user"}
    assert not library.tags.tag_exists(TagName("general", "house"))


@pytest.mark.parametrize("mode", ["learning", "off"])
def test_a_new_item_gets_no_tags_unless_its_category_is_tagging(setup: Setup, mode: str) -> None:
    learned_once(setup)
    setup.turn_on(mode)
    setup.run()
    setup.tagger.applied = applying("general:house")

    new = setup.library.add_media("blue", ("general:summer",)).id
    setup.run()

    assert setup.library.origins(new) == {"general:summer": "user"}


def test_under_automatic_new_items_get_tags_with_the_model_chosen(setup: Setup) -> None:
    setup.turn_on(model=None)
    setup.library.tags.create_tag(TagName("general", "house"))
    setup.tagger.automatic = "photos"
    setup.tagger.learned = lambda request: LearnResult("photos", tags={"general:house": READY})
    setup.tagger.applied = applying("general:house")
    first = setup.library.add_media("blue", ("general:summer",)).id
    setup.run()  # what the process does: it compares, chooses, keeps the choice
    setup.fingerprints.save_model_choice(str(TAGGED), ModelChoice("photos", 1, {}))

    second = setup.library.add_media("red", ("general:summer",)).id
    setup.auto_tagging.step()

    assert setup.library.origins(first) == {"general:summer": "user"}  # learned with nothing to add to it
    assert setup.library.origins(second) == {"general:house": "auto", "general:summer": "user"}
    assert setup.tagger.read_requests[-1] == ("photos", 1)


def test_new_items_wait_for_the_tagger_after_a_failure(setup: Setup) -> None:
    learned_once(setup)
    setup.tagger.applied = applying("general:kid")
    setup.library.tags.create_tag(TagName("general", "kid"))
    setup.tagger.fails = True
    new = setup.library.add_media("blue", ("general:summer",)).id
    setup.auto_tagging.step()

    setup.tagger.fails = False
    setup.clock.now += RETRY_AFTER_FAILURE_SECONDS
    setup.run()

    assert setup.library.origins(new)["general:kid"] == "auto"


# The thread


def test_the_thread_prepares_the_fingerprints_file_and_stops_the_tagger(setup: Setup, tmp_path: Path) -> None:
    learned_once(setup)
    path = tmp_path / "tagger" / "autotag.sqlite3"
    path.unlink()

    setup.auto_tagging.start()
    setup.auto_tagging.stop()

    assert path.exists()
    assert setup.tagger.stopped


def test_at_its_start_it_drops_what_belongs_to_files_and_categories_that_went(setup: Setup) -> None:
    kept = setup.library.add_media("red")
    in_trash = setup.library.add_media("blue")  # deleted, but it may come back
    with setup.library.database.engine.begin() as connection:
        connection.execute(text("INSERT INTO deletion (id, user_id, created_at) VALUES (7, NULL, datetime('now'))"))
        connection.execute(text("UPDATE media_item SET deletion_id = 7 WHERE id = :id"), {"id": in_trash.id})
    pictures = [Picture(kept.sha256, 0), Picture(in_trash.sha256, 0), Picture("c3" * 32, 0)]
    save(setup.fingerprints, "drawings", pictures)
    for category in (str(TAGGED), "category:gone-while-it-did-not-run"):
        setup.fingerprints.save_model_choice(category, ModelChoice("drawings", 1, {}))

    setup.auto_tagging.start()
    setup.auto_tagging.stop()

    assert read(setup.fingerprints, "drawings", pictures) == set(pictures[:2])
    assert setup.fingerprints.model_choice("category:gone-while-it-did-not-run") is None
    assert setup.fingerprints.model_choice(str(TAGGED)) is not None


# Cores


def test_the_tagger_starts_with_one_core_when_there_is_work(setup: Setup) -> None:
    learned_once(setup)

    assert setup.started_with == [1]


def test_a_new_number_of_cores_starts_a_new_tagger(setup: Setup) -> None:
    learned_once(setup)

    change_cores(setup.library.auto_tagging, 2)
    setup.run()

    assert setup.started_with == [1, 2]


# Files follow the tags their path is made of


def test_files_move_when_the_tagger_changes_a_namespace_of_the_path_template(setup: Setup) -> None:
    """The tagger learns no such namespace, but a tag it adds may imply one."""
    library = setup.library
    library.imply("general:house", "character:hero")
    library.storage.set_path_template("{character}/{year}")
    library.add_media("red", ("general:house",))
    item = library.add_media("green", ("general:barn",))
    setup.tagger.learned = adding("general:house", 1)
    setup.turn_on()

    setup.run()

    assert library.origins(item.id)["character:hero"] == "auto"
    assert setup.relayouts == [[item.id]]


def test_files_of_new_items_move_too(setup: Setup) -> None:
    library = setup.library
    library.imply("general:house", "character:hero")
    library.storage.set_path_template("{character}/{year}")
    library.add_media("red", ("general:house",))
    setup.tagger.learned = adding("general:house")
    setup.turn_on()
    setup.run()
    setup.tagger.applied = applying("general:house")

    item = library.add_media("green", ("general:barn",))
    setup.run()

    assert library.origins(item.id)["character:hero"] == "auto"
    assert setup.relayouts == [[item.id]]


def test_files_stay_when_the_tagger_changes_no_namespace_of_the_path_template(setup: Setup) -> None:
    library = setup.library
    library.imply("general:house", "character:hero")
    library.storage.set_path_template("{year}")
    library.add_media("red", ("general:house",))
    item = library.add_media("green", ("general:barn",))
    setup.tagger.learned = adding("general:house", 1)
    setup.turn_on()

    setup.run()

    assert library.origins(item.id)["character:hero"] == "auto"
    assert setup.relayouts == []


# What the web admin asks of it


def merged_into_another(library: Library) -> None:
    library.tags.create_tag(TagName("category", "drawing"))
    library.rename(str(TAGGED), "category:drawing")  # a category is renamed only into one that exists


@pytest.mark.parametrize("gone", [lambda library: library.tag_admin.delete_tag(TAGGED, None), merged_into_another])
def test_a_new_category_with_a_gone_ones_name_starts_afresh(setup: Setup, gone: Callable[[Library], object]) -> None:
    learned_once(setup)
    setup.fingerprints.save_model_choice(str(TAGGED), ModelChoice("drawings", 1, {}))
    setup.fingerprints.save_rules(str(TAGGED), MODELS["drawings"].key, {"general:house": StoredRule(b"", 0, 0.5, 0.1)})
    gone(setup.library)
    setup.library.tags.create_tag(TAGGED)

    setup.auto_tagging.step()

    assert setup.auto_tagging.state(TAGGED) == CategoryState()
    assert setup.fingerprints.model_choice(str(TAGGED)) is None
    assert setup.fingerprints.rules(str(TAGGED), MODELS["drawings"].key) == {}


def test_tags_with_a_third_of_the_examples_needed_are_kept_with_what_they_lack(setup: Setup) -> None:
    library = setup.library
    change_numbers(library.auto_tagging, "drawings", 21, 90)  # a third: 7
    items = []
    for index in range(21):
        tags = ("general:tree", *(("general:house",) if index < 7 else ()), *(("general:barn",) if index < 7 else ()))
        items.append(library.add_media(f"#{index * 12:02x}4080", tags).id)
    library.give(items[6], "auto", "general:barn")  # the tagger's own: 6 human examples
    setup.turn_on()

    setup.run()

    assert setup.auto_tagging.state(TAGGED).too_few == {"general:house": TooFewExamples(7, 14)}


def test_under_automatic_before_a_model_is_chosen_they_lack_what_the_first_comparison_needs(setup: Setup) -> None:
    library = setup.library
    change_numbers(library.auto_tagging, "drawings", 21, 90)
    change_numbers(library.auto_tagging, "photos", 30, 90)
    for index in range(7):
        library.add_media(f"#{index * 12:02x}4080", ("general:house",))
    setup.turn_on(model=None)

    setup.run()

    assert setup.auto_tagging.state(TAGGED).too_few == {"general:house": TooFewExamples(7, 14)}


turned_off_meanwhile = pytest.mark.parametrize(
    "turning_off",
    [
        lambda setup: setup.library.auto_tagging.turn(False),
        lambda setup: setup.turn_on("off"),
        lambda setup: setup.turn_on("learning"),
        lambda setup: setup.library.tag_admin.delete_tag(TAGGED, None),
    ],
    ids=["switch", "category off", "category in preview", "category deleted"],
)


@turned_off_meanwhile
def test_nothing_is_added_if_the_admin_turns_it_off_while_it_learns(
    setup: Setup, turning_off: Callable[[Setup], None]
) -> None:
    """Its automatic tags may be removed just then."""
    library = setup.library
    library.add_media("red", ("general:house",))
    item = library.add_media("green", ("general:barn",))
    setup.tagger.learned = changing_once(adding("general:house", 1), lambda: turning_off(setup))
    setup.turn_on()

    setup.run()

    assert library.auto_tags(item.id) == []


@turned_off_meanwhile
def test_a_new_item_gets_nothing_if_the_admin_turns_it_off_while_it_works(
    setup: Setup, turning_off: Callable[[Setup], None]
) -> None:
    learned_once(setup)
    applied = applying("general:house")

    def applying_while_turned_off(request: ApplyRequest) -> ApplyResult:
        turning_off(setup)
        return applied(request)

    setup.tagger.applied = applying_while_turned_off
    item = setup.library.add_media("green", ("general:barn",))
    setup.auto_tagging.step()

    assert setup.library.auto_tags(item.id) == []


def test_removing_the_automatic_tags_moves_the_files_whose_path_named_one(setup: Setup) -> None:
    library = setup.library
    library.imply("general:house", "character:hero")
    library.storage.set_path_template("{character}/{year}")
    item = library.add_media("green", ("general:house",)).id
    library.give(item, "auto", "general:house", "character:hero")
    other = library.add_media("blue", ("category:photo", "general:house")).id
    library.give(other, "auto", "general:house")

    setup.auto_tagging.remove_automatic_tags(TAGGED)

    assert library.auto_tags(item) == []
    assert library.auto_tags(other) == ["general:house"]
    assert setup.relayouts == [[item]]


def test_removing_waits_for_the_changes_the_tagger_is_saving(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    library = setup.library
    library.add_media("red", ("general:house",))
    item = library.add_media("green", ("general:barn",)).id
    setup.tagger.learned = adding("general:house", 1)
    setup.turn_on()
    saving, go_on = threading.Event(), threading.Event()
    apply = library.media.apply_automatic_tags

    def slow_apply(*arguments: Any) -> AutomaticChanges:
        saving.set()
        assert go_on.wait(5)
        return apply(*arguments)

    monkeypatch.setattr(library.media, "apply_automatic_tags", slow_apply)
    tagging = threading.Thread(target=setup.run)
    tagging.start()
    assert saving.wait(5)

    removing = threading.Thread(target=setup.auto_tagging.remove_automatic_tags, args=(TAGGED,))
    removing.start()
    removing.join(0.3)
    waited = removing.is_alive()
    go_on.set()
    removing.join(5)
    tagging.join(5)

    assert waited
    assert not removing.is_alive() and not tagging.is_alive()
    assert library.auto_tags(item) == []  # added, then removed
