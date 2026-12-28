# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
from typing import Any

from photobook_db.services.jobs._service import JobContext, JobInfo, JobKind, JobsService
from photobook_db.services.media import DeletionsService, MediaService
from photobook_db.services.previews import PreviewsService
from photobook_db.services.storage import StorageService

_logger = logging.getLogger(__name__)


class Purge:
    """Deletes for good the media of deletions that can no longer be undone: file, previews, record."""

    def __init__(
        self,
        jobs: JobsService,
        media: MediaService,
        deletions: DeletionsService,
        storage: StorageService,
        previews: PreviewsService,
    ) -> None:
        self._jobs = jobs
        self._media = media
        self._deletions = deletions
        self._storage = storage
        self._previews = previews

    def start_if_needed(self) -> JobInfo | None:
        """None if nothing has expired, or the job is queued or running already."""
        if self._jobs.has_unfinished_job(JobKind.PURGE_DELETIONS) or not self._deletions.expired_deletion_ids():
            return None

        return self._jobs.submit(JobKind.PURGE_DELETIONS, {}, None)

    def run(self, context: JobContext) -> dict[str, Any]:
        """Safe to run again after a stop: what is gone is not looked for again. Looks at each file again just before
        it goes: the admin may have set more days meanwhile, and brought some back. Also takes what is over only
        since the job started, as no second job is queued beside it."""
        total = done = removed = 0
        failed: list[dict[str, Any]] = []
        context.report_progress(done, total)
        while work := [(deletion_id, self._deletions.media_ids_of_deletion(deletion_id))
                       for deletion_id in self._deletions.expired_deletion_ids()]:
            total += sum(len(media_ids) for _deletion_id, media_ids in work)
            for deletion_id, media_ids in work:
                for media_id in media_ids:
                    if self._deletions.is_deletion_over(media_id):
                        if not self._remove(media_id):
                            failed.append({"media_id": media_id, "code": "file_not_removed"})

                        removed += 1

                    done += 1
                    context.report_progress(done, total)

                if not self._deletions.media_ids_of_deletion(deletion_id):
                    self._deletions.remove_deletion(deletion_id)

        return {"removed": removed, "failed": failed}

    def _remove(self, media_id: int) -> bool:
        """The record goes either way; False if its file stayed (logged)."""
        with self._storage.changing_files():  # not while a file moves
            record = self._media.get_media(media_id)
            file_removed = True
            try:
                self._storage.delete_library_file(record.storage_path)
            except OSError:
                _logger.exception("Could not delete the file %s of media %s for good", record.storage_path, media_id)
                file_removed = False

            self._previews.delete_previews(record.sha256, record.revision)
            self._media.remove_media_record(media_id)

        return file_removed
