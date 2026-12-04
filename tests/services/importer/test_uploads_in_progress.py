# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import pytest

from photobook_db.services.importer import UploadsInProgress


def test_lists_an_upload_until_it_ends() -> None:
    uploads = UploadsInProgress()

    with uploads.track(user_id=3) as progress:
        progress.file_name, progress.received_bytes = "beach.jpg", 1024
        [listed] = uploads.current()
        assert (listed.user_id, listed.file_name, listed.received_bytes) == (3, "beach.jpg", 1024)
        assert not listed.storing

    assert uploads.current() == []


def test_a_failed_upload_goes_too() -> None:
    uploads = UploadsInProgress()

    with pytest.raises(RuntimeError), uploads.track(user_id=3):
        raise RuntimeError("the connection broke")

    assert uploads.current() == []


def test_two_uploads_alike_end_each_on_its_own() -> None:
    uploads = UploadsInProgress()

    with uploads.track(user_id=3) as first:
        with uploads.track(user_id=3) as second:
            second.started_at = first.started_at  # alike in every field

        [left] = uploads.current()
        assert left.started_at == first.started_at

        first.received_bytes = 10
        assert uploads.current()[0].received_bytes == 10  # the first one stayed, not a copy of the second


def test_shows_copies_that_no_longer_change() -> None:
    uploads = UploadsInProgress()

    with uploads.track(user_id=3) as progress:
        [shown] = uploads.current()
        progress.received_bytes = 2048

        assert shown.received_bytes == 0
