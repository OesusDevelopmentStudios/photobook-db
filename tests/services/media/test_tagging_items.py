# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""What the media service tells and gives the tagger: events, a category's items, and the tags an item loses when
its category changes."""

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import event, text

from photobook_db.db import Database
from photobook_db.services.access import Restrictions
from photobook_db.services.media import AutomaticChange, _service
from photobook_db.services.tags import TagName

from .origins_library import TAGGED, Library


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


@pytest.fixture
def events(library: Library) -> list[tuple[str, list[int]]]:
    told: list[tuple[str, list[int]]] = []
    library.media.add_listener(lambda event, media_ids: told.append((event, media_ids)))
    return told


def delete(library: Library, *media_ids: int) -> None:
    with library.database.engine.begin() as connection:
        connection.execute(text("INSERT INTO deletion (id, user_id, created_at) VALUES (7, NULL, datetime('now'))"))
        for media_id in media_ids:
            connection.execute(text("UPDATE media SET deletion_id = 7 WHERE id = :id"), {"id": media_id})


# Events


def test_tells_of_new_items_changed_files_and_human_tag_changes(
    library: Library, events: list[tuple[str, list[int]]]
) -> None:
    item = library.add_media("red", ("general:house",)).id
    library.change(item, add=("general:kid",))
    library.media.record_file_change(item, 8, 8, 100)

    assert events == [("new", [item]), ("tags", [item]), ("file", [item])]


def test_not_of_the_taggers_own_changes(library: Library, events: list[tuple[str, list[int]]]) -> None:
    item = library.add_media("red", ("general:house",)).id
    events.clear()

    library.tagger(item, add=("general:kid",))

    assert events == []


def test_tells_of_items_that_come_back(library: Library, events: list[tuple[str, list[int]]]) -> None:
    first, second = (library.add_media(colour).id for colour in ("red", "blue"))
    delete(library, first, second)
    events.clear()

    library.deletions.undo_deletion(7)

    assert events == [("new", [first, second])]


def test_tells_of_an_item_that_comes_back_with_an_upload(
    library: Library, events: list[tuple[str, list[int]]]
) -> None:
    item = library.add_media("red").id
    delete(library, item)
    events.clear()

    library.deletions.undo_media_deletion(item, [TagName("general", "kid")])

    assert ("new", [item]) in events


def test_a_change_that_changes_nothing_tells_nothing(library: Library, events: list[tuple[str, list[int]]]) -> None:
    item = library.add_media("red", ("general:house",)).id
    events.clear()

    library.change(item, add=("general:house",))

    assert events == []


# A category's items


def test_a_categorys_items_in_the_order_they_came_without_deleted_ones(library: Library) -> None:
    first = library.add_media("red", ("general:house",)).id
    library.add_media("blue", ("category:photo",))
    deleted = library.add_media("green").id
    last = library.add_media("white", ("general:kid",)).id
    library.give(last, "auto", "general:kid")
    library.change(first, remove=("general:house",))
    library.block(first, "general:house")
    delete(library, deleted)

    items = library.media.tagging_items(TAGGED)

    assert [item.id for item in items] == [first, last]
    assert {str(tag): origin for tag, origin in items[1].tags.items()}["general:kid"] == "auto"
    assert items[0].blocked == {TagName("general", "house")}
    assert (items[0].revision, items[0].video_duration_ms) == (0, None)
    assert [item.id for item in library.media.tagging_items(TAGGED, [last, deleted])] == [last]


def test_a_video_is_seen_through_its_poster_frame(library: Library) -> None:
    item = library.add_media("red").id
    with library.database.engine.begin() as connection:
        connection.execute(
            text("UPDATE media SET media_kind = 'video', duration_ms = 2000 WHERE id = :id"), {"id": item}
        )

    assert library.media.tagging_items(TAGGED)[0].video_duration_ms == 2000


def test_each_item_has_its_category_and_none_once_it_is_removed(library: Library) -> None:
    drawing = library.add_media("red").id
    photo = library.add_media("blue", ("category:photo",)).id
    without = library.add_media("green").id
    library.change(without, remove=(str(TAGGED),))

    assert library.media.categories_of([drawing, photo, without]) == {
        drawing: TAGGED, photo: TagName("category", "photo")
    }


def test_more_items_than_sqlite_takes_values_in_one_statement(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite takes 32,766 values in one statement unless built with more: here 8, for a category of 12."""
    first, *items = [library.add_media(f"#{number * 20:02x}8040").id for number in range(12)]
    items.append(first)
    later = "(SELECT datetime(max(imported_at), '+1 day') FROM media)"
    with library.database.engine.begin() as connection:  # imported again: the import order is not the ids' order
        connection.execute(text(f"UPDATE media SET imported_at = {later} WHERE id = :id"), {"id": first})
    monkeypatch.setattr(_service, "_IDS_AT_ONCE", 3)
    engine = library.database.engine
    event.listen(
        engine, "connect", lambda connection, _record: connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 8)
    )
    engine.dispose()  # the connections made so far have the usual limit

    assert [item.id for item in library.media.tagging_items(TAGGED)] == items
    assert [item.id for item in library.media.tagging_items(TAGGED, items[::-1])] == items
    assert library.media.categories_of(items) == dict.fromkeys(items, TAGGED)


# A changed category


def test_an_item_that_changes_its_category_loses_the_taggers_tags_without_blocks(library: Library) -> None:
    item = library.add_media("red", ("general:house", "general:summer")).id
    library.give(item, "auto", "general:house")
    library.give(item, "kept", "general:summer")

    library.change(item, add=("category:photo",))

    assert library.origins(item) == {"general:summer": "kept"}
    assert library.blocks(item) == set()


def test_a_category_that_comes_with_a_tag_by_implication_counts_too(library: Library) -> None:
    item = library.add_media("red", ("general:house",)).id
    library.give(item, "auto", "general:house")
    library.imply("general:camera", "category:photo")

    library.change(item, add=("general:camera",))

    assert library.origins(item) == {"general:camera": "user"}


def test_a_category_that_comes_with_an_implication_the_admin_adds_counts_too(library: Library) -> None:
    item = library.add_media("red", ("general:house", "general:camera")).id
    library.give(item, "auto", "general:house")

    library.tag_admin.add_implication(TagName("general", "camera"), "category:photo", None)

    assert library.origins(item) == {"general:camera": "user"}


def test_a_renamed_category_keeps_the_taggers_tags(library: Library) -> None:
    item = library.add_media("red", ("general:house",)).id
    library.give(item, "auto", "general:house")

    library.rename("category:artwork", "category:drawing")

    assert library.origins(item) == {"general:house": "auto"}


def test_other_changes_keep_the_taggers_tags(library: Library) -> None:
    item = library.add_media("red", ("general:house",)).id
    library.give(item, "auto", "general:house")

    library.change(item, add=("general:kid",))
    library.media.apply_automatic_tags(
        [AutomaticChange(item, [TagName("general", "tree")])],
        Restrictions([]),
        library.auto_tagging.tagger_rules(TAGGED),
    )

    assert library.origins(item) == {"general:house": "auto", "general:kid": "user", "general:tree": "auto"}
