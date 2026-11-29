# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""User accounts, passwords, API tokens and the one-time setup of the first admin account; signed URLs for
streaming a video to a player that cannot send the login token (Qt Multimedia sends no headers). A stream URL is
signed for one file and one login, and expires after 12 hours."""

from photobook_db.services.auth._service import (
    Authentication,
    AuthService,
    NewToken,
    Role,
    TokenInfo,
    UserInfo,
    not_authenticated,
)
from photobook_db.services.auth._stream_urls import SIGNING_KEY_SETTING, StreamGrant, StreamService
from photobook_db.services.auth._validation import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH

__all__ = [
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_MIN_LENGTH",
    "SIGNING_KEY_SETTING",
    "Authentication",
    "AuthService",
    "NewToken",
    "Role",
    "StreamGrant",
    "StreamService",
    "TokenInfo",
    "UserInfo",
    "not_authenticated",
]
