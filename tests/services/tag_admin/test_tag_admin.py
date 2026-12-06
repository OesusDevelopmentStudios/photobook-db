# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Renaming, merging and deleting tags, with real files and the real worker."""

from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

import pytest
from PIL import ExifTags, Image

from photobook_db.db import Database
from photobook_db.services.access import AccessService, Restrictions
from photobook_db.services.auth import AuthService, Role
from photobook_db.services.media import MediaRecord, MediaService
from photobook_db.services.importer import ImporterService, UploadMetadata
from photobook_db.services.video_probe import VideoProbe
from photobook_db.services.jobs import JobInfo, JobKind, JobsService, Relayout
from photobook_db.services.preferences import PreferencesService
from photobook_db.services.settings import SettingsService
from photobook_db.services.storage import StorageService
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import TagName, TagsService
from photobook_db.services.previews import PreviewsService

from ...helpers import PASSWORD, raised_problem, user_tags, wait_for_job


class Library:
    def __init__(self, database: Database, tmp_path: Path) -> None:
        self.library_dir = tmp_path / "library"
        settings = SettingsService(database)
        self.tags = TagsService(database, lambda: self.storage.path_template_namespaces())
        self.storage = StorageService(database, settings, self.library_dir, self.tags.namespace_names)
        self.images = MediaService(database, self.tags, self.storage)
        thumbnails = PreviewsService(tmp_path / "thumbnails", VideoProbe())
        self.importer = ImporterService(self.images, self.tags, self.storage, thumbnails, settings, VideoProbe())
        self.access = AccessService(database, self.tags.namespace_names)
        self.preferences = PreferencesService(database, self.tags.namespace_names)
        self.jobs = JobsService(database)
        relayout = Relayout(self.jobs, self.images)
        self.jobs.register(JobKind.RELAYOUT, relayout.run)
        self.tag_admin = TagAdmin(self.tags, self.images, self.access, self.preferences, self.storage, relayout)
        auth = AuthService(database)
        self.admin = auth.create_user("admin_user", PASSWORD, Role.ADMIN)
        self.restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)

    def add_media(self, colour: str, tags: tuple[str, ...]) -> MediaRecord:
        """Taken in 2024, so its folder is <category>/<author>/2024."""
        incoming = self.importer.new_incoming_path()
        exif = Image.Exif()
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = "2024:05:01 10:00:00"
        Image.new("RGB", (8, 8), colour).save(incoming, format="JPEG", exif=exif)
        return self.importer.import_media(incoming, UploadMetadata(f"{colour}.jpg", tags=tags), None, Restrictions([]))

    def rename(self, old_tag: str, new_tag: str) -> tuple[TagName, JobInfo | None]:
        return self.tag_admin.rename_tag(TagName(*old_tag.split(":")), new_tag, self.admin.id)

    def delete(self, tag: str) -> JobInfo | None:
        return self.tag_admin.delete_tag(TagName(*tag.split(":")), self.admin.id)

    def tags_of(self, image: MediaRecord) -> list[str]:
        return user_tags(self.images.get_media(image.id).tags)

    def folder_of(self, image: MediaRecord) -> str:
        return str(PurePosixPath(self.images.get_media(image.id).storage_path).parent)

    def exists(self, tag: str) -> bool:
        return self.tags.tag_exists(TagName(*tag.split(":")))

    def wait_for(self, job: JobInfo | None) -> JobInfo:
        assert job is not None
        return wait_for_job(self.jobs, job.id)


@pytest.fixture
def library(database: Database, tmp_path: Path) -> Iterator[Library]:
    started = Library(database, tmp_path)
    started.jobs.start()
    yield started
    started.jobs.stop()


def test_renames_a_tag_on_every_item(library: Library) -> None:
    images = [library.add_media(colour, ("sunset",)) for colour in ("red", "green")]

    new_tag, job = library.rename("general:sunset", "Golden Hour")

    assert (str(new_tag), job) == ("general:golden_hour", None)  # general forms no folder: nothing moves
    assert [library.tags_of(image) for image in images] == [["general:golden_hour"]] * 2
    assert not library.exists("general:sunset")


def test_merges_into_an_existing_tag(library: Library) -> None:
    both = library.add_media("red", ("sea", "ocean"))
    one = library.add_media("green", ("sea",))

    library.rename("general:sea", "ocean")

    assert library.tags_of(both) == library.tags_of(one) == ["general:ocean"]
    assert not library.exists("general:sea")


def test_renaming_a_folder_tag_moves_the_files(library: Library) -> None:
    image = library.add_media("red", ("category:photo", "author:anon_one"))

    _new_tag, job = library.rename("author:anon_one", "author:anon_two")

    assert library.wait_for(job).result == {"moved": 1, "unchanged": 0, "failed": []}
    assert library.folder_of(image) == "photo/anon_two/2024"
    assert (library.library_dir / library.images.get_media(image.id).storage_path).is_file()


def test_new_tag_in_a_single_value_namespace_replaces_the_current_one(library: Library) -> None:
    image = library.add_media("red", ("category:photo", "painting"))

    _new_tag, job = library.rename("general:painting", "category:artwork")

    library.wait_for(job)
    assert library.tags_of(image) == ["category:artwork"]
    assert library.folder_of(image) == "artwork/_unknown/2024"


def test_tag_without_media_is_renamed_too(library: Library) -> None:
    image = library.add_media("red", ("sunset",))
    library.images.change_tags(image.id, add_tags=[], remove_tags=["sunset"], restrictions=Restrictions([]))

    assert library.rename("general:sunset", "dusk") == (TagName("general", "dusk"), None)
    assert library.exists("general:dusk") and not library.exists("general:sunset")


def test_renaming_to_the_same_tag_changes_nothing(library: Library) -> None:
    image = library.add_media("red", ("sunset",))

    assert library.rename("general:sunset", "Sunset") == (TagName("general", "sunset"), None)
    assert library.tags_of(image) == ["general:sunset"]


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda library: library.rename("general:sunset", "sunset"), id="unknown_tag_is_not_found-sunset"),
        pytest.param(lambda library: library.rename("general:sunset", "dusk"), id="unknown_tag_is_not_found-dusk"),
        pytest.param(lambda library: library.delete("general:sunset"), id="deleting_an_unknown_tag_is_not_found"),
    ],
)
def test_unknown_tag_is_not_found(library: Library, change: Callable[[Library], object]) -> None:
    assert raised_problem(lambda: change(library)).status == 404


def test_invalid_new_tag_changes_nothing(library: Library) -> None:
    image = library.add_media("red", ("rating:public",))

    problem = raised_problem(lambda: library.rename("rating:public", "rating:a|b"))

    assert problem.code == "invalid_tag"
    assert library.tags_of(image) == ["rating:public"]


@pytest.mark.parametrize(
    "change",
    [
        *(pytest.param(lambda library, old=old, new=new: library.rename(old, new),
                       id=f"the_servers_own_tags_are_not_renamed-{old}-{new}")
          for old, new in [("meta:jpeg", "meta:png"), ("meta:jpeg", "general:jpeg"), ("general:sunset", "meta:dusk")]),
        pytest.param(lambda library: library.delete("meta:jpeg"), id="the_servers_own_tags_are_not_deleted"),
    ],
)
def test_the_servers_own_tags_are_not_changed(library: Library, change: Callable[[Library], object]) -> None:
    image = library.add_media("red", ("sunset",))
    before = [str(tag) for tag in library.images.get_media(image.id).tags]

    problem = raised_problem(lambda: change(library))

    assert (problem.status, problem.code) == (422, "namespace_read_only")
    assert [str(tag) for tag in library.images.get_media(image.id).tags] == before


def test_deletes_a_tag_from_every_item(library: Library) -> None:
    images = [library.add_media(colour, ("sunset", "beach")) for colour in ("red", "green")]

    assert library.delete("general:sunset") is None
    assert [library.tags_of(image) for image in images] == [["general:beach"]] * 2
    assert not library.exists("general:sunset")


def test_deleting_a_folder_tag_moves_the_files(library: Library) -> None:
    image = library.add_media("red", ("category:photo", "author:anon_one"))

    library.wait_for(library.delete("author:anon_one"))

    assert library.folder_of(image) == "photo/_unknown/2024"


def test_restrictions_and_hidden_filters_follow_a_rename(library: Library) -> None:
    library.access.set_restricted_terms(library.restricted_user.id, ["rating:private", "character:*"])
    library.preferences.set_hidden_filters(library.restricted_user.id, ["rating:private|public", "beach"])
    image = library.add_media("red", ("rating:private",))

    library.rename("rating:private", "rating:secret")

    assert library.access.restricted_terms(library.restricted_user.id) == ["character:*", "rating:secret"]
    assert library.preferences.hidden_filters(library.restricted_user.id) == ["rating:secret|rating:public", "beach"]
    restricted_user_restrictions = library.access.restrictions_for(library.restricted_user)
    assert not library.images.is_visible(image.id, restricted_user_restrictions)


def test_removing_a_namespace_takes_its_tags_and_their_terms(library: Library) -> None:
    library.tags.create_namespace("weather", single_value=False)
    image = library.add_media("red", ("weather:sunny", "beach"))
    library.access.set_restricted_terms(library.restricted_user.id, ["weather:*", "rating:private"])
    # "weather:sunny|beach" would mean weather:beach too: a prefix at a term's start applies to all of it
    library.preferences.set_hidden_filters(library.restricted_user.id, ["weather:sunny|general:beach", "weather:*"])

    library.tag_admin.delete_namespace("weather")

    assert "weather" not in library.tags.namespace_names()
    assert library.tags_of(image) == ["general:beach"]
    assert library.access.restricted_terms(library.restricted_user.id) == ["rating:private"]
    assert library.preferences.hidden_filters(library.restricted_user.id) == ["general:beach"]


@pytest.mark.parametrize("name", ["album", "author"])  # built in; in the path template
def test_namespaces_that_cannot_go_change_nothing(library: Library, name: str) -> None:
    library.access.set_restricted_terms(library.restricted_user.id, [f"{name}:*"])

    problem = raised_problem(lambda: library.tag_admin.delete_namespace(name))

    assert (problem.status, problem.code) == (409, "namespace_in_use")
    assert library.access.restricted_terms(library.restricted_user.id) == [f"{name}:*"]


def test_restrictions_and_hidden_filters_lose_a_deleted_tag(library: Library) -> None:
    library.access.set_restricted_terms(
        library.restricted_user.id, ["rating:private", "category:photo,rating:private", "character:*"]
    )
    library.preferences.set_hidden_filters(library.restricted_user.id, ["rating:private|public"])
    image = library.add_media("red", ("rating:private",))

    library.delete("rating:private")

    assert library.access.restricted_terms(library.restricted_user.id) == ["character:*"]
    assert library.preferences.hidden_filters(library.restricted_user.id) == ["rating:public"]
    assert library.images.is_visible(image.id, library.access.restrictions_for(library.restricted_user))


def test_deleting_an_excepted_tag_keeps_the_restriction(library: Library) -> None:
    library.access.set_restricted_terms(library.restricted_user.id, ["rating:private,-album:shared"])
    shared = library.add_media("red", ("rating:private", "album:shared"))

    library.delete("album:shared")

    assert library.access.restricted_terms(library.restricted_user.id) == ["rating:private"]
    assert not library.images.is_visible(shared.id, library.access.restrictions_for(library.restricted_user))


def test_unknown_tag_leaves_the_lists_alone(library: Library) -> None:
    library.access.set_restricted_terms(library.restricted_user.id, ["general:nobody_has_it"])

    raised_problem(lambda: library.delete("general:nobody_has_it"))

    assert library.access.restricted_terms(library.restricted_user.id) == ["general:nobody_has_it"]
