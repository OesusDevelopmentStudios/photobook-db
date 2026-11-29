# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from fastapi import APIRouter

from photobook_db.api.v1 import admin, albums, auth, media, namespaces, preferences, server, tags

router = APIRouter(prefix="/api/v1")
router.include_router(server.router)
router.include_router(auth.router)
router.include_router(media.router)
router.include_router(tags.router)
router.include_router(albums.router)
router.include_router(namespaces.router)
router.include_router(preferences.router)
router.include_router(admin.router)
