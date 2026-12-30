# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging
from typing import Any

from photobook_db.services.media import MediaService
from photobook_db.services.jobs._service import JobContext, JobInfo, JobKind, JobsService

_logger = logging.getLogger(__name__)


class Relayout:
    """Media imported or retagged meanwhile already follow the template."""

    def __init__(self, jobs: JobsService, media: MediaService) -> None:
        self._jobs = jobs
        self._media = media

    def start(self, user_id: int | None, item_ids: list[int] | None = None) -> JobInfo:
        """None: all media."""
        params = {} if item_ids is None else {"media_ids": item_ids}
        return self._jobs.submit(JobKind.RELAYOUT, params, user_id)

    def run(self, context: JobContext) -> dict[str, Any]:
        item_ids = context.params.get("media_ids")
        if item_ids is None:
            item_ids = self._media.all_item_ids()

        moved = 0
        failed: list[dict[str, Any]] = []
        context.report_progress(0, len(item_ids))
        for done, item_id in enumerate(item_ids, start=1):
            try:
                moved += self._media.move_file_to_layout(item_id)
            except Exception:
                _logger.exception("Could not move the file of media %s to the new layout", item_id)
                failed.append({"media_id": item_id, "code": "move_failed"})

            context.report_progress(done, len(item_ids))

        return {"moved": moved, "unchanged": len(item_ids) - moved - len(failed), "failed": failed}
