# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from photobook_db.db import Database, SettingsStore
from photobook_db.services.media import MediaService, NewMedia
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import TagName, TagsService

BEACH = NewMedia(
    sha256="3fa2b1c9".ljust(64, "0"),
    storage_path="photo/beach.jpg",
    original_filename="beach.jpg",
    mime_type="image/jpeg",
    width=40,
    height=30,
    file_size=1234,
    taken_at=datetime(2024, 7, 14, 16, 2, 11),
    taken_at_source="exif",
    taken_at_utc_offset_minutes=None,
    imported_by_user_id=None,
)


@pytest.fixture
def tags(database: Database) -> TagsService:
    return TagsService(database, lambda: [])


@pytest.fixture
def media(database: Database, tags: TagsService, tmp_path: Path) -> MediaService:
    settings = SettingsStore(database)
    storage = StorageService(database, settings, tmp_path / "library", tags.folder_namespace_names)
    return MediaService(database, tags, storage)


def add(media: MediaService, number: int, tags: list[TagName]) -> int:
    new_media = replace(BEACH, sha256=f"{number:064x}", storage_path=f"photo/{number}.jpg")
    return media.create_media(new_media, tags).id
