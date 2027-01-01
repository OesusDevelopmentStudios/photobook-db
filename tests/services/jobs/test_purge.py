# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Deleting for good, some days after a deletion: with real files and previews, and the real worker."""

import os
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import func, select, update

from photobook_db.db import Database
from photobook_db.db.models import Deletion, item_tag
from photobook_db.services.access import Restrictions
from photobook_db.services.albums import AlbumsService
from photobook_db.services.auth import AuthService, Role
from photobook_db.services.importer import UploadMetadata
from photobook_db.services.jobs import JobKind, Purge
from photobook_db.services.media import MediaRecord
from photobook_db.services.previews import THUMBNAIL_SIZES
from photobook_db.utils.problems import Problem
from photobook_db.utils.time import utc_now

from ...helpers import PASSWORD, raised_problem, wait_for_job
from ..library_services import LibraryServices

EVERYONE = Restrictions([])


class Library(LibraryServices):
    def __init__(self, database: Database, tmp_path: Path) -> None:
        super().__init__(database, tmp_path)
        self.purge = Purge(self.jobs, self.media, self.deletions, self.storage, self.previews)
        self.jobs.register(JobKind.PURGE_DELETIONS, self.purge.run)
        self.user = AuthService(database).create_user("restricted_user", PASSWORD, Role.USER, may_delete_media=True)

    def add(self, colour: str) -> MediaRecord:
        incoming = self.importer.new_incoming_path()
        Image.new("RGB", (8, 8), colour).save(incoming, format="PNG")
        return self.importer.import_media(incoming, UploadMetadata(f"{colour}.png", tags=("summer",)), None, EVERYONE)

    def delete(self, *records: MediaRecord, days_ago: float = 0) -> int:
        """Gives the deletion's id."""
        self.deletions.delete_media([record.id for record in records], self.user, EVERYONE)
        with self.database.session() as session:
            deletion_id = session.scalar(select(func.max(Deletion.id)))
            session.execute(
                update(Deletion)
                .where(Deletion.id == deletion_id)
                .values(created_at=utc_now() - timedelta(days=days_ago))
            )
            session.commit()
            return deletion_id

    def file_of(self, record: MediaRecord) -> Path:
        return self.storage.absolute_path(record.storage_path)

    def thumbnails_of(self, record: MediaRecord) -> list[Path]:
        return [self.previews.thumbnail_path(record.sha256, size, record.revision) for size in THUMBNAIL_SIZES]

    def is_stored(self, record: MediaRecord) -> bool:
        try:
            self.media.get_media(record.id)
        except Problem:
            return False

        return True

    def deletion_count(self) -> int:
        with self.database.session() as session:
            return session.scalar(select(func.count()).select_from(Deletion)) or 0


@pytest.fixture
def worker(library: Library) -> Iterator[None]:
    library.jobs.start()
    yield
    library.jobs.stop()


def run_purge(library: Library) -> dict:
    job = library.purge.start_if_needed()
    assert job is not None
    finished = wait_for_job(library.jobs, job.id)
    assert finished.status == "done", finished.error
    return finished.result or {}


def test_deletes_for_good_what_expired(library: Library, worker: None) -> None:
    expired, fresh, kept = library.add("red"), library.add("green"), library.add("blue")
    library.delete(expired, days_ago=7.01)
    library.delete(fresh, days_ago=6.9)
    assert library.file_of(expired).exists() and all(path.exists() for path in library.thumbnails_of(expired))

    assert run_purge(library) == {"removed": 1, "failed": []}

    assert not library.file_of(expired).exists()
    assert not any(path.exists() for path in library.thumbnails_of(expired))
    assert not library.is_stored(expired)
    assert library.is_stored(fresh) and library.file_of(fresh).exists()
    assert library.is_stored(kept) and library.file_of(kept).exists()
    assert library.deletion_count() == 1  # the fresh one
    links = select(func.count()).select_from(item_tag).where(item_tag.c.item_id == expired.id)
    with library.database.session() as session:
        assert session.scalar(links) == 0


def test_a_videos_storyboard_goes_too(library: Library, worker: None) -> None:
    expired = library.add("red")
    sprite = library.previews.sprite_path(expired.sha256)
    sprite.parent.mkdir(parents=True)
    sprite.write_bytes(b"webp")
    layout = sprite.with_suffix(".json")
    layout.write_text("{}")
    library.delete(expired, days_ago=8)

    run_purge(library)

    assert not sprite.exists() and not layout.exists()


def test_leaves_what_is_brought_back_while_it_runs(
    library: Library, worker: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More days, set while the job runs, let the admin bring back what it was about to delete."""
    gone, back, waiting = library.add("red"), library.add("green"), library.add("blue")
    library.delete(gone, back, waiting, days_ago=8)
    remove = library.media.remove_media_record

    def remove_and_change_the_days(item_id: int) -> None:
        remove(item_id)
        library.deletions.set_deletions_kept_days(30)
        library.deletions.undo_media_deletion(back.id)

    monkeypatch.setattr(library.media, "remove_media_record", remove_and_change_the_days)

    assert run_purge(library) == {"removed": 1, "failed": []}

    assert not library.is_stored(gone)
    assert library.media.is_visible(back.id, EVERYONE) and library.file_of(back).exists()
    assert library.file_of(waiting).exists()
    assert [item.id for deletion in library.deletions.list_deletions() for item in deletion.items] == [waiting.id]


def test_takes_what_the_admin_ends_while_it_runs(
    library: Library, worker: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    expired, ended = library.add("red"), library.add("green")
    library.delete(expired, days_ago=8)
    deletion_id = library.delete(ended)
    created_at = library.deletions.list_deletions()[0].created_at  # the expired one is not listed
    remove = library.media.remove_media_record

    def remove_and_end_the_other(item_id: int) -> None:
        remove(item_id)
        if item_id == expired.id:
            library.deletions.end_deletion(deletion_id, created_at)
            assert library.purge.start_if_needed() is None

    monkeypatch.setattr(library.media, "remove_media_record", remove_and_end_the_other)

    assert run_purge(library) == {"removed": 2, "failed": []}

    assert not library.is_stored(ended) and not library.file_of(ended).exists()
    assert library.deletion_count() == 0
    (job,) = library.jobs.list_jobs()
    assert (job.progress_done, job.progress_total) == (2, 2)


def test_nothing_to_do_before_the_time(library: Library) -> None:
    library.delete(library.add("red"), days_ago=6.99)

    assert library.purge.start_if_needed() is None


def test_is_not_queued_twice(library: Library) -> None:
    library.delete(library.add("red"), days_ago=8)

    assert library.purge.start_if_needed() is not None  # no worker: it waits
    assert library.purge.start_if_needed() is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root may delete from a read-only folder")
def test_a_file_that_cannot_be_removed_is_reported_and_the_record_goes(library: Library, worker: None) -> None:
    stuck = library.add("red")
    library.delete(stuck, days_ago=8)
    folder = library.file_of(stuck).parent
    folder.chmod(0o500)  # its files cannot be removed
    try:
        result = run_purge(library)
    finally:
        folder.chmod(0o700)

    assert result == {"removed": 1, "failed": [{"media_id": stuck.id, "code": "file_not_removed"}]}
    assert library.file_of(stuck).exists()  # left, named in the log
    assert not library.is_stored(stuck)
    assert library.deletion_count() == 0


def test_runs_at_the_start_without_being_asked(library: Library) -> None:
    expired = library.add("red")
    library.delete(expired, days_ago=8)
    library.jobs.add_housekeeping(library.purge.start_if_needed)

    library.jobs.start()
    try:
        deadline = time.monotonic() + 10
        while library.is_stored(expired) and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        library.jobs.stop()

    assert not library.is_stored(expired)


def test_an_expired_deletion_can_no_longer_be_undone(library: Library) -> None:
    first, second = library.add("red"), library.add("green")
    deletion_id = library.delete(first, second, days_ago=7.01)

    assert raised_problem(lambda: library.deletions.undo_deletion(deletion_id)).status == 404
    assert raised_problem(lambda: library.deletions.undo_media_deletion(first.id)).status == 404
    assert not library.media.is_visible(first.id, EVERYONE)


def test_an_album_goes_once_nothing_in_it_can_come_back(library: Library, worker: None) -> None:
    albums = AlbumsService(library.database)
    first, last, other = (library.add(colour) for colour in ("red", "green", "blue"))
    for record, album in ((first, "trip"), (last, "trip"), (other, "zoo")):
        library.media.change_tags(record.id, [f"album:{album}"], [], EVERYONE)
    library.delete(first, days_ago=8)
    library.delete(last, days_ago=1)

    run_purge(library)
    assert sorted(albums.all_details()) == ["trip", "zoo"]  # the green one may come back

    library.media.remove_media_record(last.id)
    assert list(albums.all_details()) == ["zoo"]
