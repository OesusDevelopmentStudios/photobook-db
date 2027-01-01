# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""One variant each: a photo or video as it is stored, with its file."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import (
    CurrentAuthentication,
    CurrentRestrictions,
    DeletionsServiceDependency,
    FileRestrictions,
    MediaServiceDependency,
    PreviewsServiceDependency,
    RotationServiceDependency,
    StorageServiceDependency,
    StreamServiceDependency,
    TagsServiceDependency,
    VariantsServiceDependency,
)
from photobook_db.api.v1.tags import TagWithCount
from photobook_db.services.access import Restrictions
from photobook_db.services.media import MediaRecord, MediaService
from photobook_db.services.previews import THUMBNAIL_SIZES, PreviewsService, StoryboardLayout
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import SHARED_NAMESPACES
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem, problem_responses, validation_error
from photobook_db.utils.time import as_utc

router = APIRouter(prefix="/items", tags=["items"])

# A thumbnail never changes for a given SHA-256 and revision, so clients may keep it for good.
THUMBNAIL_CACHE_CONTROL = "private, max-age=31536000, immutable"

Revision = Annotated[
    Int64 | None, Query(description="Its `revision`, as the variant's links give it: caches fetch a changed file")
]


class ItemLinks(BaseModel):
    self: str
    file: str = Field(description="With `rev` once the file has changed, so caches fetch it anew")
    thumbnail: str = Field(description="As `file`; add `size`")
    storyboard: str | None = Field(default=None, exclude_if=lambda value: value is None, description="Videos only")


class VideoDetails(BaseModel):
    duration_ms: int
    video_codec: str = Field(examples=["h264"])
    audio_codec: str | None = Field(description="null: no sound", examples=["aac"])
    bitrate: int | None = Field(description="Bits per second, of the whole file")
    frame_rate: float | None


class Item(BaseModel):
    """One variant; most media have only one."""

    id: int
    media_id: int = Field(description="What it is a variant of: see GET /media/{id}")
    sha256: str
    original_filename: str
    storage_path: str = Field(description="Relative to the library folder")
    mime_type: str
    width: int = Field(description="As it is shown: after an image's EXIF orientation or a video's rotation")
    height: int
    file_size: int
    taken_at: datetime = Field(description="Local wall-clock time, without a time zone")
    taken_at_source: Literal["exif", "file_mtime", "import_time", "container"] = Field(
        description="container: a video's own recording time"
    )
    imported_at: datetime
    updated_at: datetime
    camera_make: str | None = Field(description="As an image's file names it; null for videos", examples=["Canon"])
    camera_model: str | None = Field(
        description="Likewise; some makers repeat their name in it", examples=["Canon EOS 6D"]
    )
    software: str | None = Field(
        description="Likewise: the program that wrote the file, or a phone's firmware",
        examples=["Adobe Photoshop Lightroom 6.7 (Windows)"],
    )
    revision: int = Field(description="Grows when the file changes, e.g. a saved rotation")
    tags: list[str] = Field(
        description="Its own, sorted by namespace, then name. Its media has the authors, category and albums",
        examples=[["general:summer", "rating:public"]],
    )
    auto_tags: list[str] = Field(
        description="Those of `tags` the server added automatically, in the same order. A copyright tag nobody set by "
        "hand is listed when every tag of its owner is; meta tags never are.",
        examples=[["general:summer"]],
    )
    links: ItemLinks
    media_kind: Literal["image", "video"]
    video: VideoDetails | None = Field(
        default=None, exclude_if=lambda value: value is None, description="Videos only; an image's object has none"
    )


class Storyboard(BaseModel):
    """Frames of a video at a fixed interval, in one sprite image filled row by row."""

    interval_ms: int = Field(description="Frame i shows the video at i × interval_ms", examples=[2224])
    frame_count: int = Field(examples=[100])
    frame_width: int = Field(examples=[160])
    frame_height: int = Field(examples=[90])
    columns: int = Field(description="Frames per row of the sprite", examples=[10])
    sprite: str = Field(
        description="The sprite's URL: a WebP image", examples=["/api/v1/items/1234/storyboard/sprite"]
    )


class StreamUrl(BaseModel):
    url: str = Field(
        description="The video's file without the token: for players that cannot send it",
        examples=["/api/v1/items/1234/file?t=56&exp=1795000000&sig=…"],
    )
    expires_at: datetime = Field(description="Also ends when this login ends, or the user may no longer see it")


class TagCountList(BaseModel):
    items: list[TagWithCount] = Field(
        description="Of every tag of the variant, and of the authors (author:…), category (category:…) and albums "
        "(album:…) of its media; sorted by namespace, then name"
    )


class BulkTagChanges(BaseModel):
    item_ids: list[Int64] = Field(min_length=1, max_length=1000)
    add_tags: list[str] = Field(default=[], max_length=200, examples=[["general:beach"]])
    remove_tags: list[str] = Field(default=[], max_length=200, examples=[["general:summer"]])
    include_variants: bool = Field(default=False, description="Also change their other variants that you can see")


class ChangedItems(BaseModel):
    items: list[Item] = Field(
        description="Every one of the request, in its order, then the variants included; as they are now"
    )


class Rotation(BaseModel):
    degrees: Literal[90, 180, 270] = Field(description="Clockwise, from how the image is shown now")


class RotationSupport(BaseModel):
    supported: bool = Field(description="Whether the image can be turned without losing anything")


@router.post(
    "/bulk-tags",
    summary="Change the tags of variants, one or many; all or nothing",
    description="Not authors, category or albums: see POST /media/bulk-change. A rating can be replaced, not taken "
    "off: without another it stays, as every photo and video has one.",
    responses=problem_responses(401, 404, 422),
)
def change_tags_of_many(
    changes: BulkTagChanges,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    tags: TagsServiceDependency,
) -> ChangedItems:
    tags.check_of_one_variant([*changes.add_tags, *changes.remove_tags])
    changed_ids = media_service.change_tags_of_many(
        changes.item_ids, changes.add_tags, changes.remove_tags, restrictions, changes.include_variants
    )
    records = media_service.get_media_list(changed_ids)
    return ChangedItems(items=[to_item(record) for record in records])


@router.get(
    "/{item_id}/rotation",
    summary="Whether an image can be turned",
    description="Reads the file, so ask when it matters, not for every image of a list. Videos: never.",
    responses=problem_responses(401, 404, 422),
)
def get_rotation_support(
    item_id: Int64, restrictions: CurrentRestrictions, rotations: RotationServiceDependency
) -> RotationSupport:
    return RotationSupport(supported=rotations.can_rotate(item_id, restrictions))


@router.post(
    "/{item_id}/rotation",
    summary="Turn an image, saved into its file without losing anything",
    description=(
        "JPEG and TIFF get a new EXIF orientation; PNG and BMP have their pixels turned. Other types, "
        "and files that would lose something (an animated PNG, one with 16-bit colours, transparency in some "
        "files): 422 rotation_not_supported; GET tells it beforehand. The response has the new size and the next "
        "`revision`; `sha256` stays the uploaded file's."
    ),
    responses=problem_responses(401, 404, 422),
)
def rotate_item(
    item_id: Int64,
    rotation: Rotation,
    restrictions: CurrentRestrictions,
    rotations: RotationServiceDependency,
) -> Item:
    return to_item(rotations.rotate(item_id, rotation.degrees, restrictions))


@router.get("/{item_id}", summary="One variant", responses=problem_responses(401, 404, 422))
def get_item(item_id: Int64, restrictions: CurrentRestrictions, media_service: MediaServiceDependency) -> Item:
    return to_item(media_service.get_visible_media(item_id, restrictions))


@router.delete(
    "/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete one variant; the others stay",
    responses=problem_responses(401, 403, 404, 422),
)
def delete_item(
    item_id: Int64,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    deletions: DeletionsServiceDependency,
) -> None:
    """An admin can undo it, as for POST /media/bulk-delete. 403 delete_not_allowed without the delete permission."""
    deletions.delete_media([item_id], authentication.user, restrictions)


@router.post(
    "/{item_id}/unlink",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Make this variant a photo or video of its own; the others stay linked",
    description="It keeps the authors and the category, and is right behind the others in their albums. Without other "
    "variants, nothing changes.",
    responses=problem_responses(401, 404, 422),
)
def unlink_variant(item_id: Int64, restrictions: CurrentRestrictions, variants: VariantsServiceDependency) -> None:
    variants.unlink(item_id, restrictions)


@router.get(
    "/{item_id}/tag-counts",
    summary="How many photos and videos have each of this one's tags",
    description="For the viewer's tag pane. The counts are over all media, also ones you cannot see, as in "
    "autocomplete.",
    responses=problem_responses(401, 404, 422),
)
def get_tag_counts(
    item_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    tags: TagsServiceDependency,
) -> TagCountList:
    media = media_service.get_visible_media(item_id, restrictions)
    counts = tags.media_counts(restrictions.visible_tags(media.tags))
    return TagCountList(items=[TagWithCount(tag=str(count.tag), media_count=count.media_count) for count in counts])


@router.get(
    "/{item_id}/file",
    summary="The original file; supports Range and If-None-Match. The token, or a URL from POST /items/{id}/stream",
    response_class=FileResponse,
    responses={
        200: {"content": {"image/*": {}, "video/*": {}}},
        304: {"description": "Not modified"},
        **problem_responses(401, 404),
    },
)
def get_item_file(
    item_id: Int64,
    request: Request,
    restrictions: FileRestrictions,
    media_service: MediaServiceDependency,
    storage: StorageServiceDependency,
    rev: Revision = None,
) -> Response:
    record = media_service.get_visible_media(item_id, restrictions)
    etag = f'"{record.sha256}-{record.revision}"'
    if _client_has(request, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": etag})

    return FileResponse(
        storage.absolute_path(record.storage_path),
        media_type=record.mime_type,
        filename=record.original_filename,
        content_disposition_type="inline",
        headers={"ETag": etag},
    )


@router.get(
    "/{item_id}/thumbnail",
    summary="A WebP thumbnail; the longest side is at most `size` pixels",
    response_class=FileResponse,
    responses={
        200: {"content": {"image/webp": {}}},
        304: {"description": "Not modified"},
        **problem_responses(401, 404, 422),
    },
)
def get_item_thumbnail(
    item_id: Int64,
    request: Request,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    storage: StorageServiceDependency,
    previews: PreviewsServiceDependency,
    size: Annotated[int, Query(json_schema_extra={"enum": list(THUMBNAIL_SIZES)})] = 256,
    rev: Revision = None,
) -> Response:
    if size not in THUMBNAIL_SIZES:  # query values arrive as text, so a Literal type would refuse every size
        raise validation_error("query.size", f"One of {list(THUMBNAIL_SIZES)}")

    record = media_service.get_visible_media(item_id, restrictions)
    etag = f'"{record.sha256}-{record.revision}-{size}"'
    headers = {"ETag": etag, "Cache-Control": THUMBNAIL_CACHE_CONTROL}
    if _client_has(request, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    source = storage.absolute_path(record.storage_path)
    thumbnail = previews.thumbnail_file(source, record.sha256, size, record.revision, record.duration_ms)
    return FileResponse(thumbnail, media_type="image/webp", headers=headers)


@router.get(
    "/{item_id}/storyboard",
    summary="A video's frames for previews while scrubbing; the first request makes them and may take seconds",
    responses=problem_responses(401, 404, 503),
)
def get_storyboard(
    item_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    storage: StorageServiceDependency,
    previews: PreviewsServiceDependency,
) -> Storyboard:
    record = _visible_video(item_id, restrictions, media_service)
    layout = _storyboard_of(record, storage, previews)
    return Storyboard(**layout.to_json(), sprite=f"/api/v1/items/{record.id}/storyboard/sprite")


@router.get(
    "/{item_id}/storyboard/sprite",
    summary="The storyboard's frames as one WebP image",
    response_class=FileResponse,
    responses={
        200: {"content": {"image/webp": {}}},
        304: {"description": "Not modified"},
        **problem_responses(401, 404, 503),
    },
)
def get_storyboard_sprite(
    item_id: Int64,
    request: Request,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    storage: StorageServiceDependency,
    previews: PreviewsServiceDependency,
) -> Response:
    record = _visible_video(item_id, restrictions, media_service)
    etag = f'"{record.sha256}-storyboard"'
    headers = {"ETag": etag, "Cache-Control": THUMBNAIL_CACHE_CONTROL}  # a video's file never changes
    if _client_has(request, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    _storyboard_of(record, storage, previews)
    return FileResponse(previews.sprite_path(record.sha256), media_type="image/webp", headers=headers)


@router.post(
    "/{item_id}/stream",
    summary="A URL to stream a video from without the token, for a player that cannot send it",
    responses=problem_responses(401, 404),
)
def create_stream_url(
    item_id: Int64,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    streams: StreamServiceDependency,
) -> StreamUrl:
    record = _visible_video(item_id, restrictions, media_service)
    grant = streams.grant(record.id, authentication.token_id)
    return StreamUrl(url=f"/api/v1/items/{record.id}/file?{grant.query()}", expires_at=grant.expires_at)


def _visible_video(item_id: int, restrictions: Restrictions, media_service: MediaService) -> MediaRecord:
    record = media_service.get_visible_media(item_id, restrictions)
    if record.media_kind != "video":
        raise Problem(404, "not_found", "Not a video", "This is an image; only videos have this.")

    return record


def _storyboard_of(record: MediaRecord, storage: StorageService, previews: PreviewsService) -> StoryboardLayout:
    return previews.storyboard(
        storage.absolute_path(record.storage_path), record.sha256, record.duration_ms or 0, record.width, record.height
    )


def _client_has(request: Request, etag: str) -> bool:
    if_none_match = request.headers.get("if-none-match", "")
    return etag in (tag.strip() for tag in if_none_match.split(",")) or if_none_match.strip() == "*"


def to_item(record: MediaRecord) -> Item:
    base = item_path(record.id)
    rev = revision_query(record.revision)
    return Item(
        id=record.id,
        media_id=record.media_id,
        sha256=record.sha256,
        original_filename=record.original_filename,
        storage_path=record.storage_path,
        mime_type=record.mime_type,
        width=record.width,
        height=record.height,
        file_size=record.file_size,
        taken_at=record.taken_at,
        taken_at_source=record.taken_at_source,  # type: ignore[arg-type]
        imported_at=as_utc(record.imported_at),
        updated_at=as_utc(record.updated_at),
        camera_make=record.camera_make,
        camera_model=record.camera_model,
        software=record.software,
        revision=record.revision,
        tags=[str(tag) for tag in record.tags if tag.namespace not in SHARED_NAMESPACES],
        auto_tags=[str(tag) for tag in record.auto_tags],
        links=ItemLinks(
            self=base,
            file=f"{base}/file{rev}",
            thumbnail=f"{base}/thumbnail{rev}",
            storyboard=f"{base}/storyboard" if record.media_kind == "video" else None,
        ),
        media_kind=record.media_kind,  # type: ignore[arg-type]
        video=_video_details(record),
    )


def item_path(item_id: int) -> str:
    return f"/api/v1/items/{item_id}"


def revision_query(revision: int) -> str:
    return f"?rev={revision}" if revision > 0 else ""


def _video_details(record: MediaRecord) -> VideoDetails | None:
    if record.media_kind != "video":
        return None

    return VideoDetails(
        duration_ms=record.duration_ms or 0,
        video_codec=record.video_codec or "",
        audio_codec=record.audio_codec,
        bitrate=record.bitrate,
        frame_rate=record.frame_rate,
    )
