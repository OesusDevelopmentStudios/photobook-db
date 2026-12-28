# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""An album is an album: tag on photos and videos, which keep an order in it, and what is said about the album itself:
its name and tags of its own. Those come from a vocabulary apart from the photos' and videos'."""

from photobook_db.services.albums._changes import follow_renamed_tag, merge_into
from photobook_db.services.albums._ratings import stricter_albums
from photobook_db.services.albums._service import (
    ALBUM_NAME_MAX_LENGTH,
    AUTOMATIC_RATING,
    AlbumDetails,
    AlbumNamespaceInfo,
    AlbumsService,
    album_exists,
)
from photobook_db.services.albums._tag_admin import AlbumTagAdmin, AlbumTagUse

__all__ = [
    "ALBUM_NAME_MAX_LENGTH",
    "AUTOMATIC_RATING",
    "AlbumDetails",
    "AlbumNamespaceInfo",
    "AlbumTagAdmin",
    "AlbumTagUse",
    "AlbumsService",
    "album_exists",
    "follow_renamed_tag",
    "merge_into",
    "stricter_albums",
]
