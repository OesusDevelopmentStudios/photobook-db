# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Whether a newer photobook-db is released: GitHub's latest release, asked once a day."""

from photobook_db.services.updates._fetch import RELEASES_URL, FetchFailed, Release, fetch_latest_release
from photobook_db.services.updates._service import (
    UPDATE_CHECK_SETTING,
    AvailableUpdate,
    LastCheck,
    UpdateCheck,
)
from photobook_db.services.updates._versions import parse_version, same_line

__all__ = [
    "RELEASES_URL",
    "UPDATE_CHECK_SETTING",
    "AvailableUpdate",
    "FetchFailed",
    "LastCheck",
    "Release",
    "UpdateCheck",
    "fetch_latest_release",
    "parse_version",
    "same_line",
]
