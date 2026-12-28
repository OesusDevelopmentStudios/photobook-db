# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
from typing import Any

from photobook_db.services.importer import CameraInfo, ImporterService
from photobook_db.services.jobs._service import JobContext
from photobook_db.services.media import MediaService
from photobook_db.services.storage import StorageService

_logger = logging.getLogger(__name__)


class CameraInfoReading:
    """For the images stored before the server read it on import. The update that brought it queues the job."""

    def __init__(self, media: MediaService, storage: StorageService, importer: ImporterService) -> None:
        self._media = media
        self._storage = storage
        self._importer = importer

    def run(self, context: JobContext) -> dict[str, Any]:
        media_ids = self._media.all_image_ids()
        found = 0
        failed: list[dict[str, Any]] = []
        context.report_progress(0, len(media_ids))
        for done, media_id in enumerate(media_ids, start=1):
            try:
                found += self._read(media_id)
            except Exception:
                _logger.exception("Could not read the camera and software of media %s", media_id)
                failed.append({"media_id": media_id, "code": "unreadable"})

            context.report_progress(done, len(media_ids))

        return {"found": found, "failed": failed}

    def _read(self, media_id: int) -> bool:
        """Whether the file names any."""
        with self._storage.changing_files():  # not while the file moves or a rotation rewrites it
            media = self._media.get_media(media_id)
            info = self._importer.camera_info_of(self._storage.absolute_path(media.storage_path))

        if info == CameraInfo():
            return False

        self._media.set_camera_info(media_id, info.camera_make, info.camera_model, info.software)
        return True
