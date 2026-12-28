# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The services that store media, wired as the app wires them, for tests with real files."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from PIL import ExifTags, Image

from photobook_db.db import Database, SettingsStore
from photobook_db.services.access import Restrictions
from photobook_db.services.importer import ImporterService, UploadMetadata
from photobook_db.services.jobs import JobsService
from photobook_db.services.media import DeletionsService, MediaRecord, MediaService
from photobook_db.services.previews import PreviewsService
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import TagsService
from photobook_db.services.video_probe import VideoProbe


class LibraryServices:
    def __init__(self, database: Database, tmp_path: Path, now: Callable[[], datetime] | None = None) -> None:
        """now: the importer's clock, if not the real one."""
        self.database = database
        self.library_dir = tmp_path / "library"
        self.previews_dir = tmp_path / "thumbnails"
        self.settings = SettingsStore(database)
        self.tags = TagsService(database, lambda: self.storage.path_template_namespaces())
        self.storage = StorageService(database, self.settings, self.library_dir, self.tags.folder_namespace_names)
        self.video_probe = VideoProbe()
        self.previews = PreviewsService(self.previews_dir, self.video_probe)
        self.media = MediaService(database, self.tags, self.storage)
        self.deletions = DeletionsService(database, self.settings, self.media)
        clock = {} if now is None else {"now": now}
        self.importer = ImporterService(
            self.media,
            self.deletions,
            self.tags,
            self.storage,
            self.previews,
            self.settings,
            self.video_probe,
            **clock,
        )
        self.jobs = JobsService(database)

    def add_media(self, colour: str, tags: tuple[str, ...] = ()) -> MediaRecord:
        """A small JPEG taken in 2024, named <colour>.jpg."""
        incoming = self.importer.new_incoming_path()
        exif = Image.Exif()
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = "2024:05:01 10:00:00"
        Image.new("RGB", (8, 8), colour).save(incoming, format="JPEG", exif=exif)
        return self.importer.import_media(incoming, UploadMetadata(f"{colour}.jpg", tags=tags), None, Restrictions([]))
