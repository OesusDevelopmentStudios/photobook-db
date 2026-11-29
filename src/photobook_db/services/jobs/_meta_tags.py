# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
from typing import Any

from photobook_db.services.importer import ImporterService
from photobook_db.services.media import MediaService
from photobook_db.services.jobs._service import JobContext, JobInfo, JobKind, JobsService
from photobook_db.services.storage import StorageService

_logger = logging.getLogger(__name__)


class MetaTagging:
    def __init__(
        self, jobs: JobsService, media: MediaService, storage: StorageService, importer: ImporterService
    ) -> None:
        self._jobs = jobs
        self._media = media
        self._storage = storage
        self._importer = importer

    def start_if_needed(self) -> JobInfo | None:
        """None if every media item has them, or the job is queued or running already."""
        if self._jobs.has_unfinished_job(JobKind.META_TAGS) or not self._media.ids_without_meta_tags():
            return None

        return self._jobs.submit(JobKind.META_TAGS, {}, None)

    def run(self, context: JobContext) -> dict[str, Any]:
        media_ids = self._media.ids_without_meta_tags()
        tagged = 0
        failed: list[dict[str, Any]] = []
        context.report_progress(0, len(media_ids))
        for done, media_id in enumerate(media_ids, start=1):
            try:
                self._tag(media_id)
                tagged += 1
            except Exception:
                _logger.exception("Could not read the file of media %s for its meta tags", media_id)
                failed.append({"media_id": media_id, "code": "unreadable"})

            context.report_progress(done, len(media_ids))

        return {"tagged": tagged, "failed": failed}

    def _tag(self, media_id: int) -> None:
        with self._storage.changing_files():  # not while the file moves or a rotation rewrites it
            media = self._media.get_media(media_id)
            meta_tags = self._importer.meta_tags_of(self._storage.absolute_path(media.storage_path))

        self._media.set_meta_tags(media_id, meta_tags)
