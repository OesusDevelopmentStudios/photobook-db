# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The only service that runs FFmpeg; without it installed, the server still works but takes no videos."""

from photobook_db.services.video_probe._probe_output import VideoInfo
from photobook_db.services.video_probe._service import VideoProbe

__all__ = ["VideoProbe", "VideoInfo"]
