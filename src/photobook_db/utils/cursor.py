# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Where a page of a list ended, as text the client sends back for the next page: base64url JSON."""

import base64
import json
from typing import Any

_INTEGER_LIMIT = 2**63  # SQLite's integers have 64 bits; a larger one cannot even be compared with


def encode_cursor(content: dict[str, object]) -> str:
    text = json.dumps(content, separators=(",", ":"))
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> dict[str, Any]:
    """Raises ValueError for text that encode_cursor() did not make; what is in it is the caller's to check."""
    content = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)), parse_int=_integer)
    if not isinstance(content, dict):
        raise ValueError("not a JSON object")

    return content


def _integer(digits: str) -> int:
    number = int(digits)
    if not -_INTEGER_LIMIT <= number < _INTEGER_LIMIT:
        raise ValueError("an integer SQLite cannot hold")

    return number
