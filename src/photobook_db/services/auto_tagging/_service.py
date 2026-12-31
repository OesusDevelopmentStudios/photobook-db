# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The tagger in the server: a thread that keeps every category's automatic tags up to date, one small piece of work
at a time, new items first; and then looks for pictures that are nearly the same."""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from photobook_db.services.access import AccessService
from photobook_db.services.auto_tagging._availability import HardwareCheck, Suitability
from photobook_db.services.auto_tagging._fingerprints import Fingerprints, Picture
from photobook_db.services.auto_tagging._learning_requests import (
    ApplyRequest,
    ApplyResult,
    LearnRequest,
    LearnResult,
    TagItems,
    TagResult,
)
from photobook_db.services.auto_tagging._models import MODELS
from photobook_db.services.auto_tagging._settings import AutoTaggingSettings, CategorySettings
from photobook_db.services.auto_tagging._tagger_process import TaggerFailed
from photobook_db.services.media import (
    AutomaticChange,
    AutomaticChanges,
    CategoryRules,
    MediaEvent,
    MediaService,
    TaggingItem,
    matches,
)
from photobook_db.services.previews import PreviewsService
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import (
    ALBUM_NAMESPACE,
    AUTHOR_NAMESPACE,
    CATEGORY_NAMESPACE,
    COPYRIGHT_NAMESPACE,
    META_NAMESPACE,
    RATING_NAMESPACE,
    TagName,
    TagsService,
)
from photobook_db.utils.problems import Problem

LEARN_AFTER_CHANGES_SECONDS = 600.0  # after the last change of a category's human tags
LEARN_AT_MOST_EVERY_SECONDS = 3600.0
RETRY_AFTER_FAILURE_SECONDS = 300.0
IDLE_WAIT_SECONDS = 30.0  # between looks, when nothing told the thread of work
READ_AT_ONCE = 8  # pictures in one request to the tagger process
READ_IN_ONE_STEP = 64  # by each model; then new items have their turn
THUMBNAIL_SIZE = 1024  # what the tagger reads, not the original file
# Never learned: the author, the category itself, albums, meta tags (they describe the file), copyright tags (they come
# with their owners' tags), ratings (every item has one); nor the path template's namespaces, which would move files
_NOT_LEARNED = {
    AUTHOR_NAMESPACE, CATEGORY_NAMESPACE, ALBUM_NAMESPACE, META_NAMESPACE, COPYRIGHT_NAMESPACE, RATING_NAMESPACE,
}

_logger = logging.getLogger(__name__)


class Tagger(Protocol):
    """The tagger process, or a stand-in in tests."""

    def fingerprint(self, model: str, pictures: list[tuple[Picture, Path]]) -> set[str]: ...

    def learn(self, request: LearnRequest) -> LearnResult: ...

    def apply(self, request: ApplyRequest) -> ApplyResult: ...

    def find_duplicates(self) -> int: ...

    def end_if_idle(self) -> None: ...

    def stop(self) -> None: ...


@dataclass(frozen=True)
class TooFewExamples:
    """A tag of a category with at least a third of the human examples its model needs, but not all of them."""

    examples: int
    missing: int


@dataclass
class CategoryState:
    """What the thread knows of a category since the server started; also what the web admin shows."""

    learned_at: float | None = None  # None: to learn as soon as it can
    changed_at: float | None = None  # the last change of its human tags since it learned
    model: str | None = None  # the one its last learning used
    pictures: int = 0  # its items the tagger looks at
    unread: int = 0  # of them, without a fingerprint of the model needed
    tags: dict[str, TagResult] = field(default_factory=dict)  # each learned tag's own test
    additions: dict[str, int] = field(default_factory=dict)  # by tag: items its last learning would add it to
    too_few: dict[str, TooFewExamples] = field(default_factory=dict)  # tags not learned yet, with a third up


class AutoTagging:
    def __init__(
        self,
        settings: AutoTaggingSettings,
        media: MediaService,
        access: AccessService,
        previews: PreviewsService,
        storage: StorageService,
        tags: TagsService,
        fingerprints: Fingerprints,
        start_tagger: Callable[[int], Tagger],
        hardware: Callable[[], HardwareCheck | None],
        relayout: Callable[[list[int]], object],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """start_tagger: a tagger process with this many cores; a new one when the setting changes. hardware: this
        start's check; nothing is done while it runs, or if it says not possible. relayout: moves the files of these
        media where the path template puts them now."""
        self._settings = settings
        self._media = media
        self._access = access
        self._previews = previews
        self._storage = storage
        self._tags = tags
        self._fingerprints = fingerprints
        self._start_tagger = start_tagger
        self._tagger: Tagger | None = None
        self._tagger_cores = 0
        self._hardware = hardware
        self._relayout = relayout
        self._clock = clock
        self._lock = threading.Lock()  # for what the listeners and the web admin's requests touch
        self._changing_tags = threading.Lock()  # the tagger's changes and their removal: one at a time
        self._states: dict[TagName, CategoryState] = {}
        self._settings_changes = 0  # since the start: tells whether one came while the thread worked
        self._gone: set[TagName] = set()  # categories renamed, merged or deleted since the last step
        self._new: set[int] = set()  # media to tag at once: new, back, or with a new file
        self._changed: set[int] = set()  # media whose human tags changed
        # By category and model: media whose pictures the tagger's last answer asked for, not read yet
        self._to_read: dict[TagName, dict[str, list[int]]] = {}
        self._unreadable: set[Picture] = set()  # tried again after a restart
        self._compared_at: float | None = None  # when it last looked for duplicates; None: not since the start
        self._read_at: float | None = None  # the last new fingerprints since then
        self._failed_at: float | None = None
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        media.add_listener(self._notice)
        settings.add_listener(self._settings_changed)
        settings.add_gone_listener(self._category_gone)

    def start(self) -> None:
        """The fingerprints file is prepared in the thread: checking a large one takes a moment."""
        self._thread = threading.Thread(target=self._run, name="auto tagging", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Also ends the tagger process, without waiting for its answer."""
        self._stopping.set()
        self._wake.set()
        with self._lock:
            tagger = self._tagger
        if tagger is not None:
            tagger.stop()
        if self._thread is not None:
            self._thread.join()

    def state(self, category: TagName) -> CategoryState:
        """A copy, for the web admin."""
        with self._lock:
            return replace(self._states.get(category, CategoryState()))

    def step(self) -> bool:
        """One piece of work, for the thread; gives whether there was any."""
        if not self._may_run():
            self._end_tagger_if_idle()
            return False

        self._forget_gone()
        settings_changes = self._settings_changes  # before reading them: one that comes later is noticed
        categories = [one for one in self._settings.categories() if one.mode != "off"]
        self._note_changes()
        try:
            if self._tag_new_items(categories):
                return True

            due = next((one for one in categories if self._is_due(one.category)), None)
            if due is not None:
                self._learn(due, settings_changes)
                return True

            if categories and self._is_time(self._compared_at, self._read_at):
                self._current_tagger().find_duplicates()
                self._compared_at, self._read_at = self._clock(), None
                return True
        except TaggerFailed as failure:
            minutes = RETRY_AFTER_FAILURE_SECONDS / 60
            _logger.error("The tagger failed; it tries again in %.0f minutes: %s", minutes, failure)
            self._failed_at = self._clock()
            return False

        self._end_tagger_if_idle()
        return False

    def _run(self) -> None:
        try:
            self._fingerprints.prepare()
            self._fingerprints.remove_others(self._media.all_sha256())  # of files deleted for good
            # Of categories that went while it did not run, e.g. in the standard edition
            self._fingerprints.forget_categories_except(str(one.category) for one in self._settings.categories())
        except Exception:
            _logger.exception("Auto tagging does not run: its fingerprints file cannot be used")
            return

        while not self._stopping.is_set():
            try:
                worked = self.step()
            except Exception:  # the thread must go on: the server works without it
                _logger.exception("Auto tagging failed")
                self._failed_at = self._clock()
                worked = False

            if not worked:
                self._wake.wait(IDLE_WAIT_SECONDS)
                self._wake.clear()

    def _may_run(self) -> bool:
        if self._failed_at is not None and self._clock() - self._failed_at < RETRY_AFTER_FAILURE_SECONDS:
            return False

        hardware = self._hardware()
        return self._settings.is_on() and hardware is not None and hardware.suitability != Suitability.NOT_POSSIBLE

    def _notice(self, event: MediaEvent, item_ids: list[int]) -> None:
        with self._lock:
            if event in ("new", "file"):
                self._new.update(item_ids)
            if event in ("new", "tags"):  # a new item may come with tags
                self._changed.update(item_ids)

        self._wake.set()

    def _settings_changed(self) -> None:
        with self._lock:
            self._settings_changes += 1
            for state in self._states.values():
                state.learned_at = None
            self._to_read.clear()  # the model may be another now

        self._wake.set()

    def _category_gone(self, category: TagName) -> None:
        with self._lock:
            self._gone.add(category)

        self._wake.set()

    def _forget_gone(self) -> None:
        """What it learned of categories renamed, merged or deleted: a new one of an old name starts afresh."""
        with self._lock:
            gone, self._gone = self._gone, set()
            for category in gone:
                self._states.pop(category, None)
                self._to_read.pop(category, None)
        if gone:
            self._fingerprints.forget_categories(str(category) for category in gone)

    def _note_changes(self) -> None:
        with self._lock:
            changed, self._changed = self._changed, set()

        now = self._clock()
        for category in set(self._media.categories_of(changed).values()) if changed else ():
            self._state(category).changed_at = now

    def _is_due(self, category: TagName) -> bool:
        state = self._state(category)
        return self._is_time(state.learned_at, state.changed_at)

    def _is_time(self, done_at: float | None, changed_at: float | None) -> bool:
        """For work that takes in everything: a while after the last change, and not too often."""
        if done_at is None:
            return True
        if changed_at is None:
            return False

        now = self._clock()
        return now - changed_at >= LEARN_AFTER_CHANGES_SECONDS and now - done_at >= LEARN_AT_MOST_EVERY_SECONDS

    def _tag_new_items(self, categories: list[CategorySettings]) -> bool:
        """With the rules learned before. Not in a category without a ready tag: nothing of it is read then, and the
        learning to come takes in its new items too. Gives whether there was any work."""
        with self._lock:
            new, self._new = self._new, set()
        if not new:
            return False

        worked = False
        by_category = self._media.categories_of(new)
        for settings in categories:
            model = self._model_of(settings)
            item_ids = [item_id for item_id, category in by_category.items() if category == settings.category]
            if model is None or not item_ids or not self._has_ready_tags(settings.category):
                continue

            worked = True

            rules = self._settings.tagger_rules(settings.category)
            items = self._readable(self._media.tagging_items(settings.category, item_ids), rules)
            unread = self._fingerprints.missing(MODELS[model].key, [_picture(item) for item in items])
            try:
                self._read({model: unread}, items)
            except TaggerFailed:
                with self._lock:
                    self._new.update(new)  # all of them again, after the pause
                raise

            # A step reads only a part: the rest wait for the next steps, which come at once
            still_unread = set(self._fingerprints.missing(MODELS[model].key, [_picture(item) for item in items]))
            with self._lock:
                self._new.update(item.id for item in items if _picture(item) in still_unread)
            items = [item for item in items if _picture(item) not in still_unread | self._unreadable]
            result = self._current_tagger().apply(
                ApplyRequest(
                    str(settings.category),
                    model,
                    [_picture(item) for item in items],
                    [[str(tag) for tag in item.tags] for item in items],
                    [[str(tag) for tag, origin in item.tags.items() if origin == "auto"] for item in items],
                )
            )
            if settings.mode == "tagging":
                self._apply(self._changes(items, result.add, result.take_back), rules)

        return worked

    def _has_ready_tags(self, category: TagName) -> bool:
        return any(result.ready for result in self._state(category).tags.values())

    def _learn(self, settings: CategorySettings, settings_changes: int) -> None:
        """Or read a part of what it lacks for that, and learn in a later step. settings_changes: how many there were
        when `settings` was read. If there are more at the end, the answer is outdated: nothing is read for it or added,
        and the category stays due."""
        category = settings.category
        state = self._state(category)
        rules = self._settings.tagger_rules(category)
        if self._read_on(category, rules):
            return

        items = self._readable(self._media.tagging_items(category), rules)
        human_examples, request = self._learn_request(settings, items, rules)
        result = self._current_tagger().learn(request)
        state.pictures, state.model = len(items), result.model
        if result.missing:
            item_ids = {_picture(item): item.id for item in items}
            to_read = {
                model: [item_ids[picture] for picture in pictures] for model, pictures in result.missing.items()
            }
            with self._lock:
                if self._settings_changes == settings_changes:
                    self._to_read[category] = to_read
            self._read_on(category, rules)
            return

        state.unread, state.tags = 0, result.tags
        state.additions = {tag: len(places) for tag, places in result.add.items()}
        if result.model is None:  # under Automatic, before the first comparison
            state.too_few = _too_few(human_examples, self._settings.lowest_min_examples())
        else:
            state.too_few = _too_few(human_examples, self._settings.numbers(result.model).min_examples)
        with self._lock:
            outdated = self._settings_changes != settings_changes
            if not outdated:
                state.learned_at, state.changed_at = self._clock(), None
        if outdated or settings.mode != "tagging":
            return

        changes = self._changes(items, _by_item(result.add, len(items)), _by_item(result.take_back, len(items)))
        self._apply(changes, rules)

    def _read_on(self, category: TagName, rules: CategoryRules) -> bool:
        """The next part of the pictures the tagger's last answer asked for, without asking it again: a large category's
        question is large. Gives whether any were left."""
        with self._lock:
            to_read = self._to_read.pop(category, {})
            rest = {model: item_ids[READ_IN_ONE_STEP:] for model, item_ids in to_read.items()}
            rest = {model: item_ids for model, item_ids in rest.items() if item_ids}
            if rest:
                self._to_read[category] = rest
        if not to_read:
            return False

        self._state(category).unread = len(set().union(*rest.values()))
        parts = {model: set(item_ids[:READ_IN_ONE_STEP]) for model, item_ids in to_read.items()}
        # As they are now: one may have left the category, got another file or been read meanwhile
        items = self._readable(self._media.tagging_items(category, list(set().union(*parts.values()))), rules)
        missing = {
            model: self._fingerprints.missing(
                MODELS[model].key, [_picture(item) for item in items if item.id in item_ids]
            )
            for model, item_ids in parts.items()
        }
        self._read(missing, items)
        return True

    def _changes(
        self, items: list[TaggingItem], added: list[list[str]], taken_back: list[list[str]]
    ) -> list[AutomaticChange]:
        """The tagger's answer, item by item, with the tags that still exist: an admin may rename, merge or delete one
        while the tagger works."""
        names = self._existing({text for texts in (*added, *taken_back) for text in texts})
        changes = [
            AutomaticChange(item.id, _tags(adding, names), _tags(taking_back, names))
            for item, adding, taking_back in zip(items, added, taken_back)
        ]
        return [change for change in changes if change.added or change.taken_back]

    def _apply(self, changes: list[AutomaticChange], rules: CategoryRules) -> None:
        """Not if the admin turned auto tagging or the category off meanwhile: their tags may be removed just now."""
        with self._changing_tags:
            if not self._still_tagging(rules.category):
                return

            self._moved(self._media.apply_automatic_tags(changes, self._access.restrictions_of_everyone(), rules))

    def _still_tagging(self, category: TagName) -> bool:
        if not self._settings.is_on():
            return False

        try:
            return self._settings.category(category).mode == "tagging"
        except Problem:  # renamed or deleted meanwhile
            return False

    def remove_automatic_tags(self, category: TagName | None = None) -> None:
        """Every automatic tag of a category's items, or of all items; for the admin, after turning it off. Waits for
        changes the tagger is saving, so that none of them stays."""
        with self._changing_tags:
            self._moved(self._media.remove_automatic_tags(category))

    def items_with_automatic_tags(self, category: TagName | None = None) -> int:
        return self._media.count_items_with_automatic_tags(category)

    def automatic_tag_counts(self, category: TagName) -> dict[str, int]:
        """By tag: the category's items that have it from the tagger now."""
        return {str(tag): count for tag, count in self._media.automatic_tag_counts(category).items()}

    def _moved(self, changed: AutomaticChanges) -> None:
        """The tagger learns no namespace of the path template, but a tag it adds may imply a tag of one."""
        if changed.namespaces & self._storage.path_template_namespaces():
            self._relayout(changed.item_ids)

    def _learn_request(
        self, settings: CategorySettings, items: list[TaggingItem], rules: CategoryRules
    ) -> tuple[dict[str, int], LearnRequest]:
        """Only the tags of the learned kinds, with at least the lowest number of examples. Also gives the human
        examples of every tag of those kinds."""
        not_learned = _NOT_LEARNED | self._storage.path_template_namespaces()

        def learned(tag: TagName) -> bool:
            return tag.namespace not in not_learned and not matches(tag, rules.never)

        found: dict[TagName, TagItems] = {}
        counts: list[int] = []
        for place, item in enumerate(items):
            for tag, origin in item.tags.items():
                if learned(tag):
                    examples = found.setdefault(tag, TagItems([], [], []))
                    (examples.automatic if origin == "auto" else examples.yes).append(place)
            for tag in item.blocked:
                if learned(tag):
                    found.setdefault(tag, TagItems([], [], [])).removed.append(place)
            counts.append(sum(1 for tag, origin in item.tags.items() if origin != "auto" and learned(tag)))

        lowest = self._settings.lowest_min_examples()
        numbers = {model: self._settings.numbers(model) for model in MODELS}
        request = LearnRequest(
            str(settings.category),
            settings.model,
            {model: (one.min_examples, one.min_accuracy) for model, one in numbers.items()},
            [_picture(item) for item in items],
            counts,
            {str(tag): examples for tag, examples in found.items() if len(examples.yes) >= lowest},
        )
        human_examples = {str(tag): len(examples.yes) for tag, examples in found.items()}
        return human_examples, request

    def _read(self, missing: dict[str, list[Picture]], items: list[TaggingItem]) -> None:
        """A part of it: so many with each model, in small requests. A picture that cannot be read is left out until
        the server starts again."""
        by_picture = {_picture(item): item for item in items}
        for model, pictures in missing.items():
            wanted = [picture for picture in pictures if picture not in self._unreadable][:READ_IN_ONE_STEP]
            for start in range(0, len(wanted), READ_AT_ONCE):
                batch = []
                for picture in wanted[start:start + READ_AT_ONCE]:
                    path = self._thumbnail(by_picture[picture])
                    if path is None:
                        self._unreadable.add(picture)
                    else:
                        batch.append((picture, path))

                if batch:
                    failed = self._current_tagger().fingerprint(model, batch)
                    self._read_at = self._clock()
                    self._unreadable.update(picture for picture, _path in batch if picture.sha256 in failed)

    def _thumbnail(self, item: TaggingItem) -> Path | None:
        """Made again if missing, from where the file is now: it may have moved since the items were read."""
        try:
            path = self._previews.thumbnail_path(item.sha256, THUMBNAIL_SIZE, item.revision)
            if path.exists():
                return path

            with self._storage.changing_files():
                source = self._storage.absolute_path(self._media.get_media(item.id).storage_path)
                return self._previews.thumbnail_file(
                    source, item.sha256, THUMBNAIL_SIZE, item.revision, item.video_duration_ms
                )
        except (OSError, Problem) as error:
            _logger.warning("No picture of %s for the tagger: %s", item.storage_path, error)
            return None

    def _readable(self, items: list[TaggingItem], rules: CategoryRules) -> list[TaggingItem]:
        """Without those the category skips and those that could not be read."""
        return [item for item in items if rules.skip.is_visible(item.tags) and _picture(item) not in self._unreadable]

    def _current_tagger(self) -> Tagger:
        """With the cores of the setting: the process of other cores before is ended."""
        cores = self._settings.cores()
        with self._lock:
            if self._tagger is not None and self._tagger_cores != cores:
                self._tagger.stop()
                self._tagger = None
            if self._tagger is None and not self._stopping.is_set():
                self._tagger, self._tagger_cores = self._start_tagger(cores), cores
            if self._tagger is None:
                raise TaggerFailed("The server stops")

            return self._tagger

    def _end_tagger_if_idle(self) -> None:
        if self._tagger is not None:
            self._tagger.end_if_idle()

    def _existing(self, texts: set[str]) -> dict[str, TagName]:
        """Those of the names that are tags still."""
        names = {}
        for text in texts:
            try:
                tag = self._tags.parse_tag(text)
            except Problem:
                continue

            if self._tags.tag_exists(tag):
                names[text] = tag

        return names

    def _model_of(self, settings: CategorySettings) -> str | None:
        if settings.model is not None:
            return settings.model

        choice = self._fingerprints.model_choice(str(settings.category))
        return None if choice is None else choice.model

    def _state(self, category: TagName) -> CategoryState:
        with self._lock:
            return self._states.setdefault(category, CategoryState())


def _picture(item: TaggingItem) -> Picture:
    return Picture(item.sha256, item.revision)


def _tags(texts: list[str], names: dict[str, TagName]) -> list[TagName]:
    return [names[text] for text in texts if text in names]


def _by_item(places_by_tag: dict[str, list[int]], count: int) -> list[list[str]]:
    """Each item's tags, from the places of each tag's items, as learning gives them."""
    tags: list[list[str]] = [[] for _ in range(count)]
    for tag, places in places_by_tag.items():
        for place in places:
            tags[place].append(tag)

    return tags


def _too_few(human_examples: dict[str, int], min_examples: int) -> dict[str, TooFewExamples]:
    """From a third of the examples needed: the tags the admin may want to tag a few more items with."""
    return {
        tag: TooFewExamples(examples, min_examples - examples)
        for tag, examples in human_examples.items()
        if examples * 3 >= min_examples > examples
    }
