# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A photo or video on the admin's pages: its file and its thumbnails, for the login of the web admin."""

from fastapi import Request
from fastapi.responses import FileResponse

from photobook_db.admin_web._session import PageError
from photobook_db.services.media import MediaRecord
from photobook_db.services.previews import THUMBNAIL_SIZES

_NOT_SHOWN_BY_BROWSERS = {"image/tiff", "image/jp2"}  # Safari aside: a large thumbnail stands in


def browser_shows(media: MediaRecord) -> bool:
    return media.mime_type not in _NOT_SHOWN_BY_BROWSERS


def file_response(request: Request, media: MediaRecord) -> FileResponse:
    return FileResponse(
        request.app.state.storage.absolute_path(media.storage_path),
        media_type=media.mime_type,
        filename=media.original_filename,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store"},  # once deleted for good, no copy stays in the browser
    )


def thumbnail_response(request: Request, media: MediaRecord, size: int) -> FileResponse:
    if size not in THUMBNAIL_SIZES:
        raise PageError(404, "There is no thumbnail of this size.")

    state = request.app.state
    source = state.storage.absolute_path(media.storage_path)
    thumbnail = state.previews.thumbnail_file(source, media.sha256, size, media.revision, media.duration_ms)
    return FileResponse(thumbnail, media_type="image/webp", headers={"Cache-Control": "private, max-age=3600"})
