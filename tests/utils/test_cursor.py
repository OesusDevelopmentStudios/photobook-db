# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.utils.cursor import decode_cursor, encode_cursor


def test_reads_what_it_wrote() -> None:
    content = {"v": "2025-07-14T18:03:12", "id": 2**63 - 1}

    assert decode_cursor(encode_cursor(content)) == content


def test_is_url_safe_without_padding() -> None:
    assert encode_cursor({"tag": "general:żółw?>"}) == "eyJ0YWciOiJnZW5lcmFsOlx1MDE3Y1x1MDBmM1x1MDE0Mnc_PiJ9"
    assert "=" not in encode_cursor({"id": 1})


@pytest.mark.parametrize(
    "cursor",
    ["not base64!", "bm90IGpzb24", "_w", "WzFd", "", encode_cursor({"id": 2**63}), encode_cursor({"id": -(2**63) - 1})],
    ids=["not base64", "not JSON", "not UTF-8", "a list", "empty", "too large", "too small"],
)
def test_refuses_anything_else(cursor: str) -> None:
    with pytest.raises(ValueError):
        decode_cursor(cursor)
