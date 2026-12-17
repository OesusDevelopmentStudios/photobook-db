# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Tags added by the server itself, learned from the users' tags. Only in the auto-tagging edition of the image."""

from photobook_db.services.auto_tagging._fingerprints import Fingerprints, Picture
from photobook_db.services.auto_tagging._tagger_process import (
    IDLE_LIFETIME_SECONDS,
    TaggerFailed,
    TaggerProcess,
    tagger_command,
)

__all__ = [
    "IDLE_LIFETIME_SECONDS",
    "Fingerprints",
    "Picture",
    "TaggerFailed",
    "TaggerProcess",
    "tagger_command",
]
