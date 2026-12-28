# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Stream URLs exist because Qt Multimedia sends no headers, so a player cannot send the login token."""

from photobook_db.services.auth._service import (
    Authentication,
    AuthService,
    NewToken,
    Role,
    TokenInfo,
    UserInfo,
    UserLimits,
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
    "UserLimits",
    "not_authenticated",
]
