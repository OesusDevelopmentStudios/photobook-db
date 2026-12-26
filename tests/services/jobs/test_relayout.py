# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Moving the library's files after a path template change, with real files and the real worker."""

from collections.abc import Iterator
from pathlib import Path, PurePosixPath

import pytest

from photobook_db.db import Database
from photobook_db.services.access import Restrictions
from photobook_db.services.auth import AuthService, Role
from photobook_db.services.media import MediaRecord
from photobook_db.services.jobs import JobInfo, JobKind, JobStatus, Relayout

from ...helpers import PASSWORD, wait_for_job
from ..library_services import LibraryServices


class Library(LibraryServices):
    def __init__(self, database: Database, tmp_path: Path) -> None:
        super().__init__(database, tmp_path)
        self.relayout = Relayout(self.jobs, self.media)
        self.jobs.register(JobKind.RELAYOUT, self.relayout.run)
        self.admin = AuthService(database).create_user("admin_user", PASSWORD, Role.ADMIN)

    def run_relayout(self) -> JobInfo:
        return wait_for_job(self.jobs, self.relayout.start(self.admin.id).id)

    def folders(self) -> list[str]:
        return sorted(str(PurePosixPath(record.storage_path).parent) for record in self.all_media())

    def all_media(self) -> list[MediaRecord]:
        return self.media.get_media_list(self.media.all_media_ids())


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Iterator[Library]:
    started = Library(database, tmp_path)
    started.jobs.start()
    yield started
    started.jobs.stop()


# Undo must find its file where the layout says, so a deleted one moves like the rest.
def test_moves_the_files_of_deleted_media_too(library: Library) -> None:
    deleted = library.add_media("red", ("category:photo",))
    deleter = AuthService(library.database).create_user("restricted_user", PASSWORD, may_delete_media=True)
    library.deletions.delete_media([deleted.id], deleter, Restrictions([]))
    library.storage.set_path_template("{year}/{category}")

    assert library.run_relayout().result == {"moved": 1, "unchanged": 0, "failed": []}

    (deletion,) = library.deletions.list_deletions()
    library.deletions.undo_deletion(deletion.id)
    restored = library.media.get_media(deleted.id)
    assert str(PurePosixPath(restored.storage_path).parent) == "2024/photo"
    assert (library.library_dir / restored.storage_path).is_file()


def test_moves_every_file_to_the_new_layout(library: Library) -> None:
    library.add_media("red", ("category:photo", "author:sample_artist"))
    library.add_media("green", ("category:artwork",))
    assert library.folders() == ["artwork/_unknown/2024", "photo/sample_artist/2024"]

    library.storage.set_path_template("{year}/{category}")
    job = library.run_relayout()

    assert job.status == JobStatus.DONE
    assert job.result == {"moved": 2, "unchanged": 0, "failed": []}
    assert (job.progress_done, job.progress_total) == (2, 2)
    assert library.folders() == ["2024/artwork", "2024/photo"]
    assert all((library.library_dir / record.storage_path).is_file() for record in library.all_media())
    assert not (library.library_dir / "photo").exists()


def test_files_already_in_place_stay(library: Library) -> None:
    library.add_media("red", ("category:photo",))
    library.add_media("green", ("category:artwork",))

    assert library.run_relayout().result == {"moved": 0, "unchanged": 2, "failed": []}


def test_failed_move_is_reported_and_the_rest_moves(
    library: Library, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    stuck = library.add_media("red", ("category:photo",))
    library.add_media("green", ("category:photo",))
    move_image_file = library.storage.move_media_file

    def disk_error_for_one(media_id: int, to_path: PurePosixPath) -> None:
        if media_id == stuck.id:
            raise OSError("disk unavailable")

        move_image_file(media_id, to_path)

    monkeypatch.setattr(library.storage, "move_media_file", disk_error_for_one)
    library.storage.set_path_template("{year}")
    job = library.run_relayout()

    assert job.result == {"moved": 1, "unchanged": 0, "failed": [{"media_id": stuck.id, "code": "move_failed"}]}
    assert library.media.get_media(stuck.id).storage_path == stuck.storage_path
    assert (library.library_dir / stuck.storage_path).is_file()
    assert "Could not move the file of media" in caplog.text
