# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.services.auth._passwords import hash_password, verify_password


def test_verifies_the_right_password_only() -> None:
    password_hash = hash_password("correct horse battery")

    assert verify_password(password_hash, "correct horse battery")
    assert not verify_password(password_hash, "Correct horse battery")


@pytest.mark.parametrize(
    ("password_hash", "password"),
    [
        # Even the password of the dummy hash, which is checked for unknown users to keep the timing equal
        pytest.param(None, "password of a user that does not exist", id="unknown_user_never_matches"),
        pytest.param("not an argon2 hash", "correct horse battery", id="damaged_hash_does_not_match"),
    ],
)
def test_never_matches(password_hash: str | None, password: str) -> None:
    assert not verify_password(password_hash, password)
