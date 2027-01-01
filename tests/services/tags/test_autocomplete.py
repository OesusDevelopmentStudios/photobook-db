# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime
from functools import partial

import pytest
from sqlalchemy import select

from photobook_db.db import Database
from photobook_db.db.models import Deletion, Media, MediaItem
from photobook_db.services.tags import TagName, TagSort, TagsService

from ...helpers import store_tag

# tag → number of media that carry it
TAGGED_IMAGES = {
    "author:sample_artist": 3,
    "general:samurai": 2,
    "author:sam_winchester": 1,
    "general:on_the_beach": 1,
    "general:a_b": 1,
    "general:axb": 1,
    "character:nobody_yet": 0,
}


def add_tagged_media(database: Database, image_counts: dict[str, int], first_number: int = 0) -> None:
    with database.session() as session:
        for image_number, (tag_text, image_count) in enumerate(image_counts.items(), first_number):
            store_tag(session, tag_text)
            for copy_number in range(image_count):
                image = new_image(f"{image_number:02}{copy_number:02}")
                session.add(image)
                session.flush()
                store_tag(session, tag_text, image)

        session.commit()


def new_image(unique_part: str) -> MediaItem:
    now = datetime(2026, 11, 12, 12, 0)
    return MediaItem(
        media=Media(),
        sha256=unique_part.ljust(64, "0"),
        storage_path=f"photo/{unique_part}.jpg",
        original_filename=f"{unique_part}.jpg",
        mime_type="image/jpeg",
        width=1,
        height=1,
        file_size=1,
        taken_at=now,
        taken_at_source="import_time",
        imported_at=now,
        updated_at=now,
    )


@pytest.fixture
def tags(database: Database) -> TagsService:
    add_tagged_media(database, TAGGED_IMAGES)
    return TagsService(database, lambda: frozenset({"category", "author"}))


def test_most_used_tags_come_first(tags: TagsService) -> None:
    matches = tags.tag_page().items

    assert [(str(match.tag), match.media_count) for match in matches][:2] == [
        ("author:sample_artist", 3),
        ("general:samurai", 2),
    ]


def test_tags_without_media_come_last(tags: TagsService) -> None:
    found = tags.tag_page(limit=100).items
    counts = [match.media_count for match in found]

    assert counts == sorted(counts, reverse=True) and counts[-1] == 0
    assert "character:nobody_yet" in [str(match.tag) for match in found if match.media_count == 0]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        (TagSort.MOST_USED, ["samurai", "a_b", "axb", "on_the_beach"]),
        (TagSort.LEAST_USED, ["a_b", "axb", "on_the_beach", "samurai"]),
        (TagSort.NAME, ["a_b", "axb", "on_the_beach", "samurai"]),
    ],
)
def test_sorts_also_across_pages(tags: TagsService, sort: TagSort, expected: list[str]) -> None:
    tags.create_tag(TagName("general", "0_first"))  # nothing has it
    everything = {TagSort.MOST_USED: [*expected, "0_first"]}.get(sort, ["0_first", *expected])

    found = []
    cursor = None
    for _page in everything:
        page = tags.tag_page(namespace="general", limit=1, cursor=cursor, sort=sort)
        found += [match.tag.name for match in page.items]
        cursor = page.next_cursor

    assert (found, cursor) == (everything, None)


CATEGORIES = {"category:samples": 2, "category:sam": 1}


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        (TagSort.MOST_USED, ["author:sample_artist", "category:samples", "general:samurai", "author:sam_winchester",
                             "category:sam"]),
        (TagSort.LEAST_USED, ["author:sam_winchester", "category:sam", "category:samples", "general:samurai",
                              "author:sample_artist"]),
        (TagSort.NAME, ["author:sam_winchester", "author:sample_artist", "category:sam", "category:samples",
                        "general:samurai"]),
    ],
)
@pytest.mark.parametrize("limit", [1, 2, 5])
def test_categories_stand_among_the_tags_on_every_page(
    database: Database, tags: TagsService, sort: TagSort, expected: list[str], limit: int
) -> None:
    add_tagged_media(database, CATEGORIES, first_number=50)

    found: list[str] = []
    cursor = None
    while cursor is not None or not found:
        page = tags.tag_page("sam", limit=limit, cursor=cursor, sort=sort)
        assert 0 < len(page.items) <= limit
        assert len(found) < len(expected)  # or pages that repeat would go on forever
        found += [str(match.tag) for match in page.items]
        cursor = page.next_cursor

    assert found == expected


def test_a_hidden_category_is_not_suggested(database: Database, tags: TagsService) -> None:
    add_tagged_media(database, CATEGORIES, first_number=50)
    hidden = TagName("category", "samples")

    found = tags.tag_page("sam", namespace="category", is_hidden=lambda tag: tag == hidden).items

    assert [str(match.tag) for match in found] == ["category:sam"]


def test_deleted_items_do_not_count_for_their_category(database: Database, tags: TagsService) -> None:
    add_tagged_media(database, CATEGORIES, first_number=50)
    with database.session() as session:
        deletion = Deletion(created_at=datetime(2026, 12, 1))
        session.add(deletion)
        session.flush()
        item = session.scalars(select(MediaItem).where(MediaItem.original_filename == "5000.jpg")).one()
        item.deletion_id = deletion.id
        session.commit()

    samples = TagName("category", "samples")
    assert tags.media_count(samples) == 1
    assert [count.media_count for count in tags.media_counts([samples, TagName("general", "samurai")])] == [1, 2]
    assert tags.namespace_usage("category") == (4, 2)  # with photo and artwork, which nothing has


@pytest.mark.parametrize(
    ("prefix", "namespace", "limit", "expected"),
    [
        pytest.param(
            "general:", None, 20, ["general:samurai", "general:a_b", "general:axb", "general:on_the_beach"],
            id="equally_used_tags_are_in_alphabetical_order",
        ),
        pytest.param(
            "author:sam", None, 20, ["author:sample_artist", "author:sam_winchester"],
            id="prefix_with_namespace_searches_that_namespace",
        ),
        pytest.param(
            "sam", None, 20, ["author:sample_artist", "general:samurai", "author:sam_winchester"],
            id="prefix_without_namespace_searches_all_namespaces",
        ),
        pytest.param("  On The Be", None, 20, ["general:on_the_beach"], id="typed_text_is_normalised_like_a_tag"),
        pytest.param("a_", None, 20, ["general:a_b"], id="underscore_is_not_a_wildcard"),
        pytest.param("", "Author", 20, ["author:sample_artist", "author:sam_winchester"], id="namespace_filter"),
        pytest.param("author:sam", "general", 20, [], id="contradicting_namespaces_find_nothing"),
        pytest.param("", "weather", 20, [], id="unknown_namespace_finds_nothing"),
        pytest.param("", None, 1, ["author:sample_artist"], id="limit"),
    ],
)
def test_suggestions(tags: TagsService, prefix: str, namespace: str | None, limit: int, expected: list[str]) -> None:
    assert [str(match.tag) for match in tags.tag_page(prefix, namespace, limit).items] == expected


@pytest.mark.parametrize(
    "tag, count",
    [(TagName("author", "sample_artist"), 3), (TagName("character", "nobody_yet"), 0),
     (TagName("author", "nobody"), None), (TagName("general", "sample_artist"), None)],
    ids=["used", "unused", "unknown", "other namespace"],
)
def test_counts_the_media_of_one_tag(tags: TagsService, tag: TagName, count: int | None) -> None:
    assert tags.media_count(tag) == count


def test_more_tags_take_their_place_among_the_others(tags: TagsService) -> None:
    """On every page; what counts them is only called for those found."""
    asked: list[str] = []

    def counted(name: str, count: int) -> int:
        asked.append(name)
        return count

    more = {TagName("meta", name): partial(counted, name, count) for name, count in (("sam_a", 2), ("other", 9))}
    found, cursor = [], None
    while True:
        page = tags.tag_page("sam", limit=1, cursor=cursor, more=more)
        found += [(str(match.tag), match.media_count) for match in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break

    assert found == [
        ("author:sample_artist", 3), ("general:samurai", 2), ("meta:sam_a", 2), ("author:sam_winchester", 1),
    ]
    assert set(asked) == {"sam_a"}
