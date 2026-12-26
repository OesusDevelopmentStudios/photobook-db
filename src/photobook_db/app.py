# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import logging

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI

import photobook_db
from photobook_db import admin_web
from photobook_db.api import v1
from photobook_db.config import Config
from photobook_db.db import DATABASE_FILE_NAME, SettingsStore, open_database
from photobook_db.services.access import AccessService
from photobook_db.services.album_library import AlbumLibrary
from photobook_db.services.albums import AlbumTagAdmin, AlbumsService
from photobook_db.services.auth import AuthService, StreamService
from photobook_db.services.auto_tagging import (
    FINGERPRINTS_FILE_NAME,
    AutoTagging,
    AutoTaggingSettings,
    Fingerprints,
    StartupCheck,
    TaggerProcess,
    tagger_command,
    this_machine,
)
from photobook_db.services.previews import PreviewsService
from photobook_db.services.same_machine import SameMachine
from photobook_db.services.search import SearchService
from photobook_db.services.server_settings import ServerSettings
from photobook_db.services.media import DeletionsService, MediaService, RotationService
from photobook_db.services.jobs import CameraInfoReading, JobKind, JobsService, MetaTagging, Purge, Relayout
from photobook_db.services.importer import ImportFailures, ImporterService, UploadsInProgress
from photobook_db.services.video_probe import VideoProbe
from photobook_db.services.storage import StorageService
from photobook_db.services.tag_admin import TagAdmin
from photobook_db.services.tags import TagsService
from photobook_db.services.server_management import ServerManagement
from photobook_db.services.updates import UpdateCheck
from photobook_db.services.duplicates import DuplicatesService
from photobook_db.services.variants import VariantsService
from photobook_db.utils.access_log import hide_signatures_in_access_log
from photobook_db.utils.problems import install_problem_handlers
from photobook_db.utils.time import utc_now

_logger = logging.getLogger(__name__)


def create_app(config: Config) -> FastAPI:
    """Touches no files: the database is opened at startup, when data_dir and library_dir must exist."""
    app = FastAPI(
        title="photobook-db",
        version=photobook_db.__version__,
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
        lifespan=_lifespan(config),
    )
    install_problem_handlers(app)
    app.include_router(v1.router)
    app.include_router(admin_web.router)
    app.mount(admin_web.STATIC_PATH, admin_web.static_files)
    admin_web.install_page_handlers(app)
    return app


def _lifespan(config: Config) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database = open_database(config.data_dir / DATABASE_FILE_NAME)
        app.state.database = database
        app.state.started_at = utc_now()
        app.state.auth = AuthService(database)
        app.state.video_probe = VideoProbe()
        settings = app.state.settings = SettingsStore(database)
        # Tags and storage ask each other: which namespaces exist, which ones form folder names.
        app.state.tags = TagsService(database, lambda: app.state.storage.path_template_namespaces())
        folder_namespaces = app.state.tags.folder_namespace_names
        app.state.storage = StorageService(database, settings, config.library_dir, folder_namespaces)
        app.state.storage.finish_interrupted_moves()  # before any request can touch the files
        app.state.storage.clean_incoming()
        app.state.previews = PreviewsService(config.data_dir / "thumbnails", app.state.video_probe)
        app.state.streams = StreamService(settings)
        hide_signatures_in_access_log()  # after Uvicorn has set up its logging
        app.state.albums = AlbumsService(database)
        app.state.album_tag_admin = AlbumTagAdmin(database, app.state.albums)
        app.state.media = MediaService(database, app.state.tags, app.state.storage)
        app.state.deletions = DeletionsService(database, settings, app.state.media)
        app.state.rotation = RotationService(app.state.media, app.state.storage, app.state.previews)
        app.state.variants = VariantsService(database)
        fingerprints = Fingerprints(config.data_dir / FINGERPRINTS_FILE_NAME)
        app.state.duplicates = DuplicatesService(database, fingerprints)
        app.state.search = SearchService(database, app.state.tags.namespace_names)
        app.state.access = AccessService(database, app.state.tags.namespace_names)
        app.state.importer = ImporterService(
            app.state.media,
            app.state.deletions,
            app.state.tags,
            app.state.storage,
            app.state.previews,
            settings,
            app.state.video_probe,
        )
        app.state.import_failures = ImportFailures(database)
        app.state.uploads_in_progress = UploadsInProgress()
        app.state.jobs = JobsService(database)
        relayout = Relayout(app.state.jobs, app.state.media)
        app.state.jobs.register(JobKind.RELAYOUT, relayout.run)
        meta_tagging = MetaTagging(app.state.jobs, app.state.media, app.state.storage, app.state.importer)
        app.state.jobs.register(JobKind.META_TAGS, meta_tagging.run)
        camera_info = CameraInfoReading(app.state.media, app.state.storage, app.state.importer)
        app.state.jobs.register(JobKind.CAMERA_INFO, camera_info.run)
        purge = app.state.purge = Purge(
            app.state.jobs, app.state.media, app.state.deletions, app.state.storage, app.state.previews
        )
        app.state.jobs.register(JobKind.PURGE_DELETIONS, purge.run)
        app.state.jobs.add_housekeeping(purge.start_if_needed)  # also right after the start
        app.state.jobs.add_housekeeping(app.state.import_failures.remove_expired)
        app.state.server_settings = ServerSettings(app.state.storage, app.state.importer, relayout, settings)
        hardware = None
        if config.auto_tagging_models is not None:
            hardware = _hardware_check(config, lambda: app.state.auto_tagging.cores())

        app.state.auto_tagging = AutoTaggingSettings(
            database, settings, app.state.tags, app.state.access, hardware.result if hardware else lambda: None
        )
        app.state.tag_admin = TagAdmin(
            app.state.tags,
            app.state.media,
            app.state.access,
            app.state.storage,
            relayout,
            app.state.auto_tagging,
        )
        app.state.album_library = AlbumLibrary(
            database, app.state.albums, app.state.tags, app.state.tag_admin
        )
        app.state.same_machine = SameMachine(
            config.host_machine_id_file, config.host_library_dir or config.library_dir
        )
        meta_tagging.start_if_needed()
        app.state.jobs.start()
        app.state.server_management = ServerManagement(
            config.manage_dir,
            config.library_dir,
            config.data_dir,
            host_folders=(config.host_library_dir, config.host_data_dir),
        )
        app.state.updates = UpdateCheck(settings, photobook_db.__version__)
        app.state.updates.start()
        app.state.auto_tagger = None
        if hardware is not None:
            app.state.auto_tagger = _auto_tagger(config, app, hardware, relayout)
            hardware.start()
            app.state.auto_tagger.start()
        _announce_setup_code(app.state.auth)
        yield
        if hardware is not None:
            app.state.auto_tagger.stop()
            hardware.stop()
        app.state.updates.stop()
        app.state.jobs.stop()
        database.close()

    return lifespan


def _hardware_check(config: Config, cores: Callable[[], int]) -> StartupCheck:
    """With the cores the tagger will have."""
    assert config.auto_tagging_models is not None
    models = config.auto_tagging_models
    return StartupCheck(
        lambda: this_machine(config.data_dir),
        lambda file: TaggerProcess(tagger_command(models, file, cores(), normal_priority=True)),
        config.auto_tagging_forced,
    )


def _auto_tagger(config: Config, app: FastAPI, hardware: StartupCheck, relayout: Relayout) -> AutoTagging:
    """Only in the auto-tagging edition."""
    assert config.auto_tagging_models is not None
    models, fingerprints_file = config.auto_tagging_models, config.data_dir / FINGERPRINTS_FILE_NAME
    return AutoTagging(
        app.state.auto_tagging,
        app.state.media,
        app.state.access,
        app.state.previews,
        app.state.storage,
        app.state.tags,
        Fingerprints(fingerprints_file),
        lambda cores: TaggerProcess(tagger_command(models, fingerprints_file, cores)),
        hardware.result,
        lambda media_ids: relayout.start(None, media_ids),
    )


def _announce_setup_code(auth: AuthService) -> None:
    setup_code = auth.setup_code()
    if setup_code is not None:
        _logger.warning(
            "No admin account exists yet. Create it at /admin/setup on this server with the setup code %s",
            setup_code,
        )
