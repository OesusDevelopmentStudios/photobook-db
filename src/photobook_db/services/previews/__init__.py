# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Smaller pictures of the stored media for the desktop app: thumbnails for the grid and the viewer (WebP,
upright, by SHA-256 and revision; a video's from its poster frame), and a video's storyboard, frames at a fixed
interval in one WebP sprite for previews above the scrub bar. A storyboard is made on its first request rather
than at import, so a folder import of many videos stays quick."""

from photobook_db.services.previews._layout import StoryboardLayout, storyboard_layout
from photobook_db.services.previews._service import THUMBNAIL_SIZES, PreviewsService, storyboard_unavailable

__all__ = ["THUMBNAIL_SIZES", "PreviewsService", "StoryboardLayout", "storyboard_layout", "storyboard_unavailable"]
