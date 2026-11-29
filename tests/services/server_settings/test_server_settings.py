# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from pathlib import Path

import pytest

from photobook_db.db import Database
from photobook_db.services.media import MediaService
from photobook_db.services.importer import (
    DEFAULT_MAX_IMAGE_UPLOAD_BYTES,
    DEFAULT_MAX_VIDEO_UPLOAD_BYTES,
    ImporterService,
)
from photobook_db.services.video_probe import VideoProbe
from photobook_db.services.jobs import JobKind, JobsService, JobStatus, Relayout
from photobook_db.services.server_settings import ServerSettings, ServerSettingsInfo, SettingsChanges
from photobook_db.services.settings import SettingsService
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import TagsService
from photobook_db.services.previews import PreviewsService
from photobook_db.utils.problems import Problem

DEFAULTS = ServerSettingsInfo(
    path_template="{category}/{author}/{year}",
    max_image_upload_bytes=DEFAULT_MAX_IMAGE_UPLOAD_BYTES,
    max_video_upload_bytes=DEFAULT_MAX_VIDEO_UPLOAD_BYTES,
    web_accent_color="#3daee9",
    library_dir=Path("/srv/library"),
    import_dir=Path("/srv/import"),
)


@pytest.fixture
def server_settings(database: Database, tmp_path: Path) -> ServerSettings:
    """The worker is not started: relayout jobs stay queued."""
    settings = SettingsService(database)
    tags = TagsService(database, lambda: storage.path_template_namespaces())
    storage = StorageService(database, settings, Path("/srv/library"), tags.namespace_names)
    images = MediaService(database, tags, storage)
    importer = ImporterService(
        images, tags, storage, PreviewsService(tmp_path / "thumbnails", VideoProbe()), settings, VideoProbe()
    )
    relayout = Relayout(JobsService(database), images)
    return ServerSettings(storage, importer, relayout, settings, Path("/srv/import"))


def test_shows_the_defaults(server_settings: ServerSettings) -> None:
    assert server_settings.current() == DEFAULTS


def test_changes_the_given_settings_only(server_settings: ServerSettings) -> None:
    settings, job = server_settings.change(SettingsChanges(max_image_upload_bytes=50_000_000), None)

    assert settings.max_image_upload_bytes == 50_000_000
    assert settings.path_template == DEFAULTS.path_template
    assert job is None
    assert server_settings.current() == settings


def test_changes_the_video_limit_on_its_own(server_settings: ServerSettings) -> None:
    settings, _job = server_settings.change(SettingsChanges(max_video_upload_bytes=8 * 1024**3), None)

    assert settings.max_image_upload_bytes == DEFAULT_MAX_IMAGE_UPLOAD_BYTES
    assert settings.max_video_upload_bytes == 8 * 1024**3
    assert server_settings.current() == settings


def test_new_path_template_starts_a_relayout(server_settings: ServerSettings) -> None:
    settings, job = server_settings.change(SettingsChanges(path_template=" {year}/{category} "), user_id=None)

    assert settings.path_template == "{year}/{category}"
    assert job is not None and (job.kind, job.status) == (JobKind.RELAYOUT, JobStatus.QUEUED)


def test_same_path_template_moves_nothing(server_settings: ServerSettings) -> None:
    assert server_settings.change(SettingsChanges(path_template=DEFAULTS.path_template), None)[1] is None


@pytest.mark.parametrize(
    "changes",
    [
        SettingsChanges(path_template="{nonsense}", max_image_upload_bytes=50_000_000),
        SettingsChanges(path_template="{year}", max_image_upload_bytes=1),
        SettingsChanges(max_image_upload_bytes=50_000_000, max_video_upload_bytes=65 * 1024**3),
        SettingsChanges(path_template="{year}", web_accent_color="blue"),
    ],
    ids=["template", "upload limit", "video upload limit", "accent colour"],
)
def test_one_invalid_setting_changes_nothing(server_settings: ServerSettings, changes: SettingsChanges) -> None:
    with pytest.raises(Problem) as raised:
        server_settings.change(changes, None)

    assert raised.value.status == 422
    assert server_settings.current() == DEFAULTS


def test_accent_colour_is_stored_in_lowercase(server_settings: ServerSettings) -> None:
    settings, _job = server_settings.change(SettingsChanges(web_accent_color=" #E93A9A "), None)

    assert settings.web_accent_color == "#e93a9a"
    assert server_settings.web_accent_color() == "#e93a9a"


@pytest.mark.parametrize("color", ["blue", "#3daee", "#3daee9ff", "3daee9", "#gggggg"])
def test_accent_colour_must_be_rrggbb(server_settings: ServerSettings, color: str) -> None:
    with pytest.raises(Problem) as raised:
        server_settings.change(SettingsChanges(web_accent_color=color), None)

    assert raised.value.extra["errors"][0]["field"] == "web_accent_color"
