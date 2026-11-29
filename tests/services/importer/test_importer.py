# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The import flow with the real services on a temporary database, library and thumbnail folder."""

import hashlib
from datetime import datetime
from pathlib import Path

import pytest
from PIL import ExifTags, Image
from sqlalchemy import func, select

from photobook_db.db import Database
from photobook_db.db.models import Media as MediaRow
from photobook_db.db.models import User
from photobook_db.services.access import Restrictions
from photobook_db.services.media import MediaRecord, MediaService
from photobook_db.services.importer import (
    DEFAULT_MAX_IMAGE_UPLOAD_BYTES,
    DEFAULT_MAX_VIDEO_UPLOAD_BYTES,
    ImporterService,
    UploadMetadata,
)
from photobook_db.services.video_probe import VideoProbe
from photobook_db.services.settings import SettingsService
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import TagsService
from photobook_db.services.previews import PreviewsService
from photobook_db.utils.problems import Problem

from ...tag_lists import user_tags

IMPORT_TIME = datetime(2026, 11, 12, 9, 30)
NO_RESTRICTIONS = Restrictions([])


class Library:
    """The services the importer needs, and the folders they use."""

    def __init__(self, database: Database, tmp_path: Path) -> None:
        self.database = database
        self.library_dir = tmp_path / "library"
        self.previews_dir = tmp_path / "thumbnails"
        self.settings = SettingsService(database)
        self.tags = TagsService(database, lambda: self.storage.path_template_namespaces())
        self.storage = StorageService(database, self.settings, self.library_dir, self.tags.namespace_names)
        self.video_probe = VideoProbe()
        self.previews = PreviewsService(self.previews_dir, self.video_probe)
        self.images = MediaService(database, self.tags, self.storage)
        self.importer = ImporterService(
            self.images,
            self.tags,
            self.storage,
            self.previews,
            self.settings,
            self.video_probe,
            now=lambda: IMPORT_TIME,
        )

    def import_media(self, incoming: Path, metadata: UploadMetadata, user_id: int | None) -> MediaRecord:
        """For a user without restrictions."""
        return self.importer.import_media(incoming, metadata, user_id, NO_RESTRICTIONS)

    def incoming_image(self, size: tuple[int, int] = (40, 30), taken: str | None = None, colour: str = "teal") -> Path:
        incoming = self.importer.new_incoming_path()
        exif = Image.Exif()
        if taken is not None:
            exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = taken

        Image.new("RGB", size, colour).save(incoming, format="JPEG", exif=exif)
        return incoming

    def library_files(self) -> list[str]:
        return sorted(
            str(path.relative_to(self.library_dir))
            for path in self.library_dir.rglob("*")
            if path.is_file() and ".incoming" not in path.parts
        )

    def assert_nothing_stored(self) -> None:
        assert self.library_files() == []
        assert list((self.library_dir / ".incoming").iterdir()) == []
        assert not self.previews_dir.exists() or not any(self.previews_dir.rglob("*.webp"))
        with self.database.session() as session:
            assert session.scalar(select(func.count()).select_from(MediaRow)) == 0


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Library:
    return Library(database, tmp_path)


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def refused(action: object) -> Problem:
    with pytest.raises(Problem) as raised:
        action()  # type: ignore[operator]
    return raised.value


# --- Imports that succeed

def test_stores_the_item_where_its_tags_and_date_say(library: Library) -> None:
    incoming = library.incoming_image(taken="2024:07:14 18:30:05")
    sha256 = sha256_of(incoming)
    file_size = incoming.stat().st_size
    metadata = UploadMetadata("beach.JPG", tags=("category:photo", "author:Sample Artist", "summer"))

    record = library.import_media(incoming, metadata, user_id=None)

    expected_path = f"photo/sample_artist/2024/beach_{sha256[:8]}.jpg"
    assert record.storage_path == expected_path
    assert library.library_files() == [expected_path]
    assert not incoming.exists()
    assert (record.mime_type, record.width, record.height, record.file_size) == ("image/jpeg", 40, 30, file_size)
    assert (record.taken_at, record.taken_at_source) == (datetime(2024, 7, 14, 18, 30, 5), "exif")
    assert [str(tag) for tag in record.tags] == [  # with the file's meta tags, which the server adds
        "author:sample_artist", "category:photo", "general:summer", "meta:jpeg", "meta:low_res", "meta:still_image"
    ]
    assert library.previews.thumbnail_path(sha256, 256).exists()


def test_records_who_imported_the_item(library: Library) -> None:
    with library.database.session() as session:
        user = User(username="restricted_user", password_hash="x", role="user", created_at=IMPORT_TIME)
        session.add(user)
        session.commit()
        user_id = user.id

    record = library.import_media(library.incoming_image(), UploadMetadata("a.jpg"), user_id=user_id)

    assert record.imported_by_user_id == user_id


def test_date_comes_from_the_file_time_without_exif(library: Library) -> None:
    metadata = UploadMetadata("scan.jpg", file_mtime=datetime(2019, 3, 1, 10, 0))

    record = library.import_media(library.incoming_image(), metadata, user_id=None)

    assert (record.taken_at, record.taken_at_source) == (datetime(2019, 3, 1, 10, 0), "file_mtime")


def test_date_is_the_import_time_without_anything_else(library: Library) -> None:
    record = library.import_media(library.incoming_image(), UploadMetadata("scan.jpg"), user_id=None)

    assert (record.taken_at, record.taken_at_source) == (IMPORT_TIME, "import_time")


def test_later_tag_replaces_earlier_one_in_single_value_namespace(library: Library) -> None:
    metadata = UploadMetadata("art.jpg", tags=("category:photo", "category:artwork"))

    record = library.import_media(library.incoming_image(), metadata, user_id=None)

    assert user_tags(record.tags) == ["category:artwork"]
    assert record.storage_path.startswith("artwork/")


def test_item_without_tags_goes_to_unknown_folders(library: Library) -> None:
    record = library.import_media(library.incoming_image(), UploadMetadata("a.jpg"), user_id=None)

    assert record.storage_path.startswith("_unknown/_unknown/2026/")


def test_client_checksum_may_be_in_capitals(library: Library) -> None:
    incoming = library.incoming_image()
    metadata = UploadMetadata("a.jpg", client_sha256=sha256_of(incoming).upper())

    library.import_media(incoming, metadata, user_id=None)


def test_taken_file_name_gets_a_number(library: Library) -> None:
    incoming = library.incoming_image()
    taken_path = library.library_dir / "_unknown/_unknown/2026" / f"a_{sha256_of(incoming)[:8]}.jpg"
    taken_path.parent.mkdir(parents=True)
    taken_path.write_bytes(b"a different file")

    record = library.import_media(incoming, UploadMetadata("a.jpg"), user_id=None)

    assert record.storage_path.endswith("_2.jpg")


# --- Imports that are refused; nothing may be left behind

def test_refuses_a_file_damaged_on_the_way(library: Library) -> None:
    metadata = UploadMetadata("a.jpg", client_sha256="0" * 64)

    problem = refused(lambda: library.import_media(library.incoming_image(), metadata, user_id=None))

    assert (problem.status, problem.code) == (422, "checksum_mismatch")
    library.assert_nothing_stored()


def test_refuses_a_duplicate_and_keeps_the_existing_item(library: Library) -> None:
    first = library.import_media(library.incoming_image(), UploadMetadata("a.jpg"), user_id=None)
    again = library.incoming_image()  # the same picture, so the same bytes

    problem = refused(
        lambda: library.import_media(again, UploadMetadata("b.jpg", tags=("summer",)), user_id=None)
    )

    assert (problem.status, problem.code) == (409, "duplicate_media")
    assert problem.extra["existing_media_id"] == first.id
    assert not again.exists()
    assert library.library_files() == [first.storage_path]
    assert library.previews.thumbnail_path(first.sha256, 256).exists()
    assert user_tags(library.images.get_media(first.id).tags) == []


def test_refuses_an_invalid_tag(library: Library) -> None:
    metadata = UploadMetadata("a.jpg", tags=("rating:public", "a|b"))

    problem = refused(lambda: library.import_media(library.incoming_image(), metadata, user_id=None))

    assert (problem.status, problem.code) == (422, "invalid_tag")
    library.assert_nothing_stored()


def test_refuses_a_file_that_is_not_an_image(library: Library) -> None:
    incoming = library.importer.new_incoming_path()
    incoming.write_text("not an image")

    problem = refused(lambda: library.import_media(incoming, UploadMetadata("notes.jpg"), user_id=None))

    assert (problem.status, problem.code) == (415, "unsupported_media_type")
    library.assert_nothing_stored()


def test_refuses_damaged_image_data(library: Library) -> None:
    incoming = library.incoming_image(size=(400, 300))
    whole = incoming.read_bytes()
    incoming.write_bytes(whole[: len(whole) // 2])  # the header is fine, the picture is cut off

    problem = refused(lambda: library.import_media(incoming, UploadMetadata("a.jpg"), user_id=None))

    assert problem.detail == "The image data is damaged."
    library.assert_nothing_stored()


def test_removes_the_stored_file_when_recording_fails(library: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    def database_fails(*_arguments: object) -> None:
        raise RuntimeError("database is gone")

    monkeypatch.setattr(library.images, "create_media", database_fails)

    with pytest.raises(RuntimeError):
        library.import_media(library.incoming_image(), UploadMetadata("a.jpg"), user_id=None)

    library.assert_nothing_stored()
    assert [path.name for path in library.library_dir.iterdir()] == [".incoming"]  # empty folders removed too


# --- Copies of files on the server, for folder imports

def test_copy_leaves_the_source_alone(library: Library, tmp_path: Path) -> None:
    source = tmp_path / "beach.jpg"
    library.incoming_image().rename(source)
    source_bytes = source.read_bytes()

    record = library.importer.import_copy(source, UploadMetadata("beach.jpg"), None, NO_RESTRICTIONS)

    assert source.read_bytes() == source_bytes
    assert (library.library_dir / record.storage_path).read_bytes() == source_bytes
    assert list((library.library_dir / ".incoming").iterdir()) == []


def test_copy_of_a_duplicate_is_refused_before_copying(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = library.import_media(library.incoming_image(), UploadMetadata("a.jpg"), user_id=None)
    source = tmp_path / "again.jpg"
    library.incoming_image().rename(source)
    monkeypatch.setattr(library.importer, "new_incoming_path", lambda: pytest.fail("copied a duplicate"))

    problem = refused(lambda: library.importer.import_copy(source, UploadMetadata("b.jpg"), None, NO_RESTRICTIONS))

    assert (problem.code, problem.extra["existing_media_id"]) == ("duplicate_media", first.id)
    assert source.exists()


def test_refuses_an_image_over_the_image_limit(library: Library) -> None:
    incoming = library.incoming_image()
    limit = incoming.stat().st_size - 1
    library.settings.set("max_image_upload_bytes", limit)  # videos keep their larger limit

    problem = refused(lambda: library.import_media(incoming, UploadMetadata("a.jpg"), None))

    assert (problem.status, problem.code, problem.extra["limit_bytes"]) == (413, "file_too_large", limit)
    assert "images" in problem.detail
    library.assert_nothing_stored()


def test_takes_an_image_of_exactly_the_limit(library: Library) -> None:
    incoming = library.incoming_image()
    library.settings.set("max_image_upload_bytes", incoming.stat().st_size)

    library.import_media(incoming, UploadMetadata("a.jpg"), None)


def test_copy_over_both_limits_is_refused_before_reading_it(
    library: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "large.jpg"
    library.incoming_image().rename(source)
    library.settings.set("max_image_upload_bytes", 100)
    library.settings.set("max_video_upload_bytes", 200)
    monkeypatch.setattr(
        "photobook_db.services.importer._service.file_sha256", lambda _path: pytest.fail("hashed a file too large")
    )
    monkeypatch.setattr(library.importer, "new_incoming_path", lambda: pytest.fail("copied a file too large"))

    problem = refused(lambda: library.importer.import_copy(source, UploadMetadata("a.jpg"), None, NO_RESTRICTIONS))

    assert (problem.code, problem.extra["limit_bytes"]) == ("file_too_large", 200)
    assert source.exists()
    library.assert_nothing_stored()


def test_copy_over_its_kinds_limit_is_refused(library: Library, tmp_path: Path) -> None:
    source = tmp_path / "large.jpg"
    library.incoming_image().rename(source)
    library.settings.set("max_image_upload_bytes", 100)

    problem = refused(lambda: library.importer.import_copy(source, UploadMetadata("a.jpg"), None, NO_RESTRICTIONS))

    assert (problem.code, problem.extra["limit_bytes"]) == ("file_too_large", 100)
    assert source.exists()
    library.assert_nothing_stored()


def test_copy_of_a_file_that_is_not_an_image_is_refused(library: Library, tmp_path: Path) -> None:
    source = tmp_path / "notes.txt"
    source.write_text("not an image")

    problem = refused(lambda: library.importer.import_copy(source, UploadMetadata("notes.txt"), None, NO_RESTRICTIONS))

    assert problem.code == "unsupported_media_type"
    assert source.exists()
    library.assert_nothing_stored()


# --- Settings and housekeeping

def test_upload_limits_have_defaults_and_can_be_changed(library: Library) -> None:
    assert library.importer.max_image_upload_bytes() == DEFAULT_MAX_IMAGE_UPLOAD_BYTES == 200 * 1024 * 1024
    assert library.importer.max_video_upload_bytes() == DEFAULT_MAX_VIDEO_UPLOAD_BYTES == 4 * 1024**3

    library.importer.set_max_image_upload_bytes(2 * 1024**2)
    library.importer.set_max_video_upload_bytes(3 * 1024**2)

    assert library.importer.max_image_upload_bytes() == 2 * 1024**2
    assert library.importer.max_video_upload_bytes() == 3 * 1024**2


@pytest.mark.parametrize(("image_limit", "video_limit", "largest"), [(5000, 3000, 5000), (5000, 9000, 9000)])
def test_largest_upload_is_the_larger_limit(library: Library, image_limit: int, video_limit: int, largest: int) -> None:
    library.settings.set("max_image_upload_bytes", image_limit)
    library.settings.set("max_video_upload_bytes", video_limit)

    assert library.importer.largest_upload_bytes() == largest


@pytest.mark.parametrize(
    ("setter", "limit", "allowed"),
    [
        ("set_max_image_upload_bytes", 1024**2 - 1, False),
        ("set_max_image_upload_bytes", 10 * 1024**3, True),
        ("set_max_image_upload_bytes", 10 * 1024**3 + 1, False),
        ("set_max_video_upload_bytes", 1024**2 - 1, False),
        ("set_max_video_upload_bytes", 64 * 1024**3, True),
        ("set_max_video_upload_bytes", 64 * 1024**3 + 1, False),
    ],
)
def test_upload_limits_have_a_range(library: Library, setter: str, limit: int, allowed: bool) -> None:
    change = getattr(library.importer, setter)
    if allowed:
        change(limit)
        return

    assert refused(lambda: change(limit)).code == "validation_error"


def test_interrupted_uploads_are_removed(library: Library) -> None:
    leftover = library.incoming_image()

    library.storage.clean_incoming()

    assert not leftover.exists()
