# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re

from photobook_db.db.models import USERNAME_MAX_LENGTH
from photobook_db.utils.problems import validation_error

PASSWORD_MIN_LENGTH = 8  # NIST SP 800-63B minimum
PASSWORD_MAX_LENGTH = 1024  # long passphrases are fine; only absurd inputs are refused

_USERNAME_PATTERN = re.compile(rf"[a-z0-9._-]{{1,{USERNAME_MAX_LENGTH}}}")


def normalized_username(username: str) -> str:
    return username.strip().lower()


def check_username(username: str) -> None:
    if not _USERNAME_PATTERN.fullmatch(username):
        raise validation_error(
            "username",
            f"1 to {USERNAME_MAX_LENGTH} characters: letters a-z, digits, '.', '_' and '-'",
        )


def check_password(password: str) -> None:
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        raise validation_error("password", f"{PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters")
