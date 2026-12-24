# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The camera and software of images stored before the server read them on import."""

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import ExifTags, Image
from sqlalchemy import update

from photobook_db.db import Database
from photobook_db.db.models import Media
from photobook_db.services.access import Restrictions
from photobook_db.services.importer import UploadMetadata
from photobook_db.services.jobs import CameraInfoReading, JobKind
from photobook_db.services.media import MediaRecord

from ...helpers import wait_for_job
from ..library_services import LibraryServices


class Library(LibraryServices):
    def __init__(self, database: Database, tmp_path: Path) -> None:
        super().__init__(database, tmp_path)
        self.jobs.register(JobKind.CAMERA_INFO, CameraInfoReading(self.media, self.storage, self.importer).run)

    def add_older_media(self, colour: str, model: str | None = None) -> MediaRecord:
        incoming = self.importer.new_incoming_path()
        exif = Image.Exif()
        if model is not None:
            exif[ExifTags.Base.Make] = "Sample"
            exif[ExifTags.Base.Model] = model

        Image.new("RGB", (8, 8), colour).save(incoming, format="JPEG", exif=exif)
        image = self.importer.import_media(incoming, UploadMetadata(f"{colour}.jpg"), None, Restrictions([]))
        self.media.set_camera_info(image.id, None, None, None)
        return self.media.get_media(image.id)

    def run_job(self) -> dict[str, object] | None:
        return wait_for_job(self.jobs, self.jobs.submit(JobKind.CAMERA_INFO, {}, None).id).result


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Iterator[Library]:
    services = Library(database, tmp_path)
    services.jobs.start()
    yield services
    services.jobs.stop()


def test_reads_the_images_stored_before(library: Library) -> None:
    photo = library.add_older_media("red", "Camera 1")
    drawing = library.add_older_media("green")

    assert library.run_job() == {"found": 1, "failed": []}

    read = library.media.get_media(photo.id)
    assert (read.camera_make, read.camera_model, read.software) == ("Sample", "Camera 1", None)
    assert read.updated_at == photo.updated_at
    assert library.media.get_media(drawing.id) == drawing


def test_an_unreadable_file_is_reported_and_the_rest_read(library: Library) -> None:
    missing = library.add_older_media("red", "Camera 1")
    found = library.add_older_media("green", "Camera 2")
    library.storage.absolute_path(missing.storage_path).unlink()

    assert library.run_job() == {"found": 1, "failed": [{"media_id": missing.id, "code": "unreadable"}]}
    assert library.media.get_media(found.id).camera_model == "Camera 2"


def test_leaves_videos_out(library: Library) -> None:
    video = library.add_older_media("red", "Camera 1")
    with library.database.session() as session:
        session.execute(update(Media).where(Media.id == video.id).values(media_kind="video"))
        session.commit()

    assert library.run_job() == {"found": 0, "failed": []}


def test_waits_while_files_change(library: Library) -> None:
    photo = library.add_older_media("red", "Camera 1")
    with library.storage.changing_files():
        job = library.jobs.submit(JobKind.CAMERA_INFO, {}, None)
        time.sleep(0.2)
        assert library.media.get_media(photo.id).camera_model is None

    wait_for_job(library.jobs, job.id)
    assert library.media.get_media(photo.id).camera_model == "Camera 1"
