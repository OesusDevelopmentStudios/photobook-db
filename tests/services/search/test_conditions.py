# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Queries run against a small library on a real database."""

from datetime import datetime

import pytest
from sqlalchemy import select, update

from photobook_db.db import Database
from photobook_db.db.models import Album, Media, MediaItem
from photobook_db.services.search import TagMatch, matching_condition, parse_query, tag_matches
from photobook_db.services.tags import TagName

from ...helpers import NAMESPACES, store_tag

# name → (tags, taken_at)
LIBRARY = {
    "beach": (
        ["category:photo", "rating:public", "general:summer", "general:on_the_beach", "album:vacation_2024"],
        datetime(2024, 7, 14, 16, 2),
    ),
    "sunset_art": (["category:artwork", "author:sample_artist", "rating:private"], datetime(2025, 1, 10, 9, 0)),
    "duo": (
        ["category:artwork", "author:first_artist", "author:second_artist", "rating:restricted"],
        datetime(2025, 6, 30, 23, 59),
    ),
    "family": (
        ["category:photo", "rating:public", "character:hero", "album:vacation_2025"],
        datetime(2025, 7, 1, 0, 0),
    ),
    "untagged": ([], datetime(2023, 3, 3, 3, 3)),
}


@pytest.fixture
def library(database: Database) -> Database:
    with database.session() as session:
        for number, (name, (tags, taken_at)) in enumerate(LIBRARY.items()):
            image = MediaItem(
                media=Media(),
                sha256=f"{number:064x}",
                storage_path=f"{name}.jpg",
                original_filename=f"{name}.jpg",
                mime_type="image/jpeg",
                width=1,
                height=1,
                file_size=1,
                taken_at=taken_at,
                taken_at_source="exif",
                imported_at=taken_at,
                updated_at=taken_at,
            )
            session.add(image)
            session.flush()
            for tag_text in tags:
                store_tag(session, tag_text, image)

        session.commit()

    return database


def found(database: Database, query: str) -> set[str]:
    condition = matching_condition(parse_query(query, NAMESPACES))
    with database.session() as session:
        file_names = session.scalars(select(MediaItem.original_filename).where(condition))
        return {file_name.removesuffix(".jpg") for file_name in file_names}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", {"beach", "sunset_art", "duo", "family", "untagged"}),
        ("category:artwork", {"sunset_art", "duo"}),
        ("summer,on_the_beach", {"beach"}),
        ("summer,hero", set()),
        ("rating:private|restricted", {"sunset_art", "duo"}),
        ("-rating:private|restricted", {"beach", "family", "untagged"}),  # untagged images are not excluded
        ("category:photo -album:vacation_2024", {"family"}),
        ("album:vacation*", {"beach", "family"}),
        ("author:first*,second*", {"duo"}),
        ("character:*", {"family"}),
        ("(category:photo,rating:public)|(category:artwork,author:sample_artist)", {"beach", "family", "sunset_art"}),
        ("(category:photo,-rating:public)|category:artwork", {"sunset_art", "duo"}),
        ("category:art*", {"sunset_art", "duo"}),
        ("-category:*", {"untagged"}),
        ("category:photo@sample_studio", set()),  # categories have no owners, nor do authors
        ("author:sample_artist@sample_studio", set()),
        ("year:2025", {"sunset_art", "duo", "family"}),
        ("year:2024|2023", {"beach", "untagged"}),
        ("month:2025-07", {"family"}),
        ("date:2025-01-01..2025-06-30", {"sunset_art", "duo"}),  # the last day counts until midnight
        ("nonexistent", set()),
    ],
)
def test_finds_the_matching_media(library: Database, query: str, expected: set[str]) -> None:
    assert found(library, query) == expected


@pytest.fixture
def named_library(library: Database) -> Database:
    """Two albums share a name"""
    with library.session() as session:
        session.execute(update(Album).values(name="Écoles & Summer trip"))
        store_tag(session, "album:other", session.scalars(select(MediaItem)).all()[1])
        session.commit()

    return library


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ('album:"écoles & summer TRIP"', {"beach", "family"}),  # any case, not of ASCII letters only
        ('album:"Écoles & Summer"', set()),
        ('album:"éCOLES &"*', {"beach", "family"}),
        ('album:"summer trip"', set()),
        ('album:"Other"', {"sunset_art"}),
        ('-album:"Other"*', {"beach", "duo", "family", "untagged"}),
        ('album:"vacation_2024"', set()),  # its tag, not its name
        ("album:vacation_2024", {"beach"}),
        ('"On the Beach"', {"beach"}),
        ('author:"first a"*', {"duo"}),
        ('author:"Sample Artist"|"second artist"', {"sunset_art", "duo"}),
    ],
)
def test_finds_albums_by_name_and_tags_as_typed(named_library: Database, query: str, expected: set[str]) -> None:
    assert found(named_library, query) == expected


@pytest.mark.parametrize("query", ['album:"Écoles & Summer trip"', 'album:"Écoles"*'])
def test_an_album_hidden_from_the_user_has_no_name(named_library: Database, query: str) -> None:
    condition = matching_condition(parse_query(query, NAMESPACES), {"vacation_2024"})
    with named_library.session() as session:
        assert session.scalars(select(MediaItem.original_filename).where(condition)).all() == ["family.jpg"]


@pytest.mark.parametrize("query", ["category:artwork", "author:first*", "character:*", "summer"])
def test_tag_matches_agrees_with_the_database(library: Database, query: str) -> None:
    [match] = parse_query(query, NAMESPACES).operands
    assert isinstance(match, TagMatch)
    in_memory = {
        name
        for name, (tag_texts, _taken_at) in LIBRARY.items()
        if any(tag_matches(match, TagName(*text.split(":"))) for text in tag_texts)
    }

    assert in_memory == found(library, query)
