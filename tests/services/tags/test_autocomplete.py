# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime

import pytest
from sqlalchemy import select

from photobook_db.db import Database
from photobook_db.db.models import Media, MediaItem, Namespace, Tag, item_tag
from photobook_db.services.tags import TagName, TagSort, TagsService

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


def add_tagged_media(database: Database, image_counts: dict[str, int]) -> None:
    with database.session() as session:
        namespace_rows = session.execute(select(Namespace.name, Namespace.id))
        namespace_ids = {name: namespace_id for name, namespace_id in namespace_rows}
        for image_number, (tag_text, image_count) in enumerate(image_counts.items()):
            namespace_name, name = tag_text.split(":")
            tag = Tag(namespace_id=namespace_ids[namespace_name], name=name)
            session.add(tag)
            session.flush()
            for copy_number in range(image_count):
                image = new_image(f"{image_number:02}{copy_number:02}")
                session.add(image)
                session.flush()
                session.execute(item_tag.insert().values(item_id=image.id, tag_id=tag.id))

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
