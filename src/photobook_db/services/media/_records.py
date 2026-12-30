# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""A media item as the services give it."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from photobook_db.db.models import MediaItem
from photobook_db.services.media._stored_tags import tags_with_origins_of
from photobook_db.services.tags import COPYRIGHT_NAMESPACE, META_NAMESPACE, TagName


@dataclass(frozen=True)
class NewMedia:
    sha256: str
    storage_path: str
    original_filename: str
    mime_type: str
    width: int
    height: int
    file_size: int
    taken_at: datetime  # local wall-clock time
    taken_at_source: str
    taken_at_utc_offset_minutes: int | None
    imported_by_user_id: int | None
    camera_make: str | None = None
    camera_model: str | None = None
    software: str | None = None
    media_kind: str = "image"  # or "video"; the rest only for videos
    duration_ms: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    bitrate: int | None = None
    frame_rate: float | None = None


@dataclass(frozen=True)
class MediaRecord:
    id: int
    sha256: str
    storage_path: str
    original_filename: str
    mime_type: str
    width: int
    height: int
    file_size: int
    taken_at: datetime
    taken_at_source: str
    taken_at_utc_offset_minutes: int | None
    imported_at: datetime
    updated_at: datetime
    imported_by_user_id: int | None
    tags: list[TagName]  # sorted by namespace, then name
    auto_tags: list[TagName]  # those of `tags` the tagger gave, in the same order
    revision: int = 0
    camera_make: str | None = None
    camera_model: str | None = None
    software: str | None = None
    media_kind: str = "image"
    duration_ms: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None  # None: no sound
    bitrate: int | None = None
    frame_rate: float | None = None
    variant_group: int | None = None  # not for users: VariantsService says which variants they see


def record_of(session: Session, media: MediaItem) -> MediaRecord:
    return record_with_tags(media, tags_with_origins_of(session, [media.id]).get(media.id, []))


def record_with_tags(media: MediaItem, tags_with_origins: list[tuple[TagName, str]]) -> MediaRecord:
    tags = [tag for tag, _origin in tags_with_origins]
    return MediaRecord(
        id=media.id,
        sha256=media.sha256,
        storage_path=media.storage_path,
        original_filename=media.original_filename,
        mime_type=media.mime_type,
        width=media.width,
        height=media.height,
        file_size=media.file_size,
        taken_at=media.taken_at,
        taken_at_source=media.taken_at_source,
        taken_at_utc_offset_minutes=media.taken_at_utc_offset_minutes,
        imported_at=media.imported_at,
        updated_at=media.updated_at,
        imported_by_user_id=media.imported_by_user_id,
        tags=tags,
        auto_tags=_automatic(tags_with_origins),
        revision=media.revision,
        camera_make=media.camera_make,
        camera_model=media.camera_model,
        software=media.software,
        media_kind=media.media_kind,
        duration_ms=media.duration_ms,
        video_codec=media.video_codec,
        audio_codec=media.audio_codec,
        bitrate=media.bitrate,
        frame_rate=media.frame_rate,
        variant_group=media.variant_group,
    )


def _automatic(tags: list[tuple[TagName, str]]) -> list[TagName]:
    """Those the tagger gave. A copyright tag nobody set by hand counts as given by the tagger unless a human gave one
    of its owner's tags, or of a game it owns (hero@sample_game for the studio); a meta tag describes the file, whoever
    added it."""
    games = {tag.name: tag.owner for tag, _origin in tags if tag.namespace == COPYRIGHT_NAMESPACE and tag.owner}
    owners_by_humans = {tag.owner for tag, origin in tags if tag.owner is not None and origin not in ("auto", "owner")}
    owners_by_humans |= {games[owner] for owner in owners_by_humans if owner in games}
    automatic = []
    for tag, origin in tags:
        if tag.namespace == COPYRIGHT_NAMESPACE:
            by_tagger = origin == "owner" and tag.name not in owners_by_humans
        else:
            by_tagger = origin == "auto" and tag.namespace != META_NAMESPACE

        if by_tagger:
            automatic.append(tag)

    return automatic
