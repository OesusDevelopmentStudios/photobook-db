# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError

from photobook_db.api.v1._upload_receiver import METADATA_PART, receive_upload
from photobook_db.api.v1.dependencies import (
    CurrentAuthentication,
    CurrentRestrictions,
    FileRestrictions,
    DeletionsServiceDependency,
    MediaServiceDependency,
    ImporterServiceDependency,
    ImportFailuresDependency,
    UploadsInProgressDependency,
    PreviewsServiceDependency,
    RotationServiceDependency,
    SearchServiceDependency,
    StorageServiceDependency,
    StreamServiceDependency,
    TagsServiceDependency,
    VariantsServiceDependency,
)
from photobook_db.api.v1.tags import TagWithCount
from photobook_db.services.access import Restrictions
from photobook_db.services.media import MediaRecord, MediaService, VariantsService
from photobook_db.services.importer import UploadMetadata
from photobook_db.services.previews import THUMBNAIL_SIZES, PreviewsService, StoryboardLayout
from photobook_db.services.search import DEFAULT_LIMIT, MAX_LIMIT, MediaKind, Order, SearchRequest, Sort
from photobook_db.services.storage import StorageService
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem, problem_responses, validation_error, validation_errors
from photobook_db.utils.time import as_utc

router = APIRouter(prefix="/media", tags=["media"])

# A thumbnail never changes for a given SHA-256 and revision, so clients may keep it for good.
THUMBNAIL_CACHE_CONTROL = "private, max-age=31536000, immutable"

SearchText = Annotated[
    str,
    Query(
        max_length=2000,
        description="Search query, e.g. category:artwork -rating:private. Text in quotes may have spaces. Not by "
        "album, but meta:in_album finds what is in one you may see, meta:has_variants what has variants you may see",
    ),
]
AlbumName = Annotated[
    str | None, Query(max_length=200, description="Only this album's media: the name of an album: tag, e.g. trip")
]
Revision = Annotated[
    Int64 | None, Query(description="Its `revision`, as the media object's links give it: caches fetch a changed file")
]
MediaKindFilter = Annotated[MediaKind | None, Query(description="Only images or only videos; left out: both")]


class MediaLinks(BaseModel):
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


class MediaObject(BaseModel):
    id: int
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
        description="Sorted by namespace, then name", examples=[["category:photo", "general:summer"]]
    )
    auto_tags: list[str] = Field(
        description="Those of `tags` the server added automatically, in the same order. A copyright tag nobody set by "
        "hand is listed when every tag of its owner is; meta tags never are.",
        examples=[["general:summer"]],
    )
    links: MediaLinks
    media_kind: Literal["image", "video"]
    variant_count: int = Field(description="How many variants you can see, this one included; 0 if there is no other")
    video: VideoDetails | None = Field(
        default=None, exclude_if=lambda value: value is None, description="Videos only; an image's object has none"
    )


class MediaList(BaseModel):
    items: list[MediaObject]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null on the last page")
    total: int | None = Field(
        description="All the search finds, over all its pages, variants as one; on the first page only"
    )


class Storyboard(BaseModel):
    """Frames of a video at a fixed interval, in one sprite image filled row by row."""

    interval_ms: int = Field(description="Frame i shows the video at i × interval_ms", examples=[2224])
    frame_count: int = Field(examples=[100])
    frame_width: int = Field(examples=[160])
    frame_height: int = Field(examples=[90])
    columns: int = Field(description="Frames per row of the sprite", examples=[10])
    sprite: str = Field(
        description="The sprite's URL: a WebP image", examples=["/api/v1/media/1234/storyboard/sprite"]
    )


class StreamUrl(BaseModel):
    url: str = Field(
        description="The video's file without the token: for players that cannot send it",
        examples=["/api/v1/media/1234/file?t=56&exp=1795000000&sig=…"],
    )
    expires_at: datetime = Field(description="Also ends when this login ends, or the user may no longer see it")


class TagCountList(BaseModel):
    items: list[TagWithCount] = Field(description="Every tag of the media item, in its object's order")


class BulkTagChanges(BaseModel):
    media_ids: list[Int64] = Field(min_length=1, max_length=1000)
    add_tags: list[str] = Field(default=[], max_length=200, examples=[["author:sample_artist"]])
    remove_tags: list[str] = Field(default=[], max_length=200, examples=[["general:summer"]])


class BulkDeletion(BaseModel):
    media_ids: list[Int64] = Field(min_length=1, max_length=1000)


class DeletedCount(BaseModel):
    deleted: int = Field(description="How many photos and videos; an id given twice counts once")


class ChangedMedia(BaseModel):
    items: list[MediaObject] = Field(description="Every media item of the request, in its order, as it is now")


class VariantLink(BaseModel):
    media_ids: list[Int64] = Field(
        min_length=2, max_length=1000, description="The first one becomes the first variant you see"
    )


class VariantList(BaseModel):
    items: list[MediaObject] = Field(
        description="All variants you can see, this one included, the first one first; empty if there is no other"
    )


class Rotation(BaseModel):
    degrees: Literal[90, 180, 270] = Field(description="Clockwise, from how the image is shown now")


class RotationSupport(BaseModel):
    supported: bool = Field(description="Whether the image can be turned without losing anything")


class UploadMetadataModel(BaseModel):
    original_filename: str = Field(min_length=1, max_length=255, examples=["IMG_2041.jpg"])
    file_mtime: datetime | None = Field(default=None, description="The original file's modification time")
    client_sha256: str | None = Field(default=None, pattern="^[0-9a-fA-F]{64}$")
    tags: list[str] = Field(default=[], max_length=200, examples=[["category:photo", "summer"]])


_UPLOAD_REQUEST_BODY = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file", "metadata"],
                "properties": {
                    "file": {"type": "string", "format": "binary", "description": "The photo or video"},
                    "metadata": {
                        "type": "string",
                        "description": "JSON: original_filename, file_mtime?, client_sha256?, tags?",
                        "example": '{"original_filename": "IMG_2041.jpg", "tags": ["category:photo", "summer"]}',
                    },
                },
            }
        }
    },
}


@router.get(
    "",
    summary="Search and list photos and videos",
    description="Variants show as one: of those that you can see and the search finds, only the first is listed.",
    responses=problem_responses(400, 401, 422),
)
def search_media(
    restrictions: CurrentRestrictions,
    search: SearchServiceDependency,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
    q: SearchText = "",
    sort: Annotated[Sort, Query(description="album: the order media were added to `album`; needs it")] = Sort.TAKEN_AT,
    order: Annotated[Order, Query(description="Ignored for sort=random and sort=album")] = Order.DESC,
    seed: Annotated[Int64 | None, Query(description="Required for sort=random: same seed, same order")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=500, description="next_cursor of the previous page")] = None,
    album: AlbumName = None,
    media_kind: MediaKindFilter = None,
    variants_of: Annotated[
        Int64 | None,
        Query(description="A media id: only this item and its variants, i.e. the one that shows for them in a search"),
    ] = None,
) -> MediaList:
    request = SearchRequest(
        query=q,
        sort=sort,
        order=order,
        seed=seed,
        limit=limit,
        cursor=cursor,
        album=album,
        media_kind=media_kind,
        variants_of=variants_of,
    )
    visible_media = restrictions.visible_media_filter()
    hidden_albums = restrictions.hidden_albums
    page = search.search(request, visible_media, hidden_albums)
    total = None
    if cursor is None:
        total = search.count(q, visible_media, album, media_kind, hidden_albums, variants_of)

    return MediaList(
        items=_media_objects(media_service.get_media_list(page.item_ids), restrictions, variants),
        next_cursor=page.next_cursor,
        total=total,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Upload one photo or video",
    responses=problem_responses(401, 409, 413, 415, 422),
    openapi_extra={"requestBody": _UPLOAD_REQUEST_BODY},
)
async def upload_media(
    request: Request,
    response: Response,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    importer: ImporterServiceDependency,
    import_failures: ImportFailuresDependency,
    uploads: UploadsInProgressDependency,
    variants: VariantsServiceDependency,
) -> MediaObject:
    # Async only to stream the file in; the database and the files are used from the thread pool.
    incoming = await run_in_threadpool(importer.new_incoming_path)
    largest = await run_in_threadpool(importer.largest_upload_bytes)
    with uploads.track(authentication.user.id) as progress:  # shown to the admins meanwhile
        try:
            # The importer checks the limit for the kind of file once it knows what the file is.
            metadata_json = await receive_upload(request, incoming, largest, progress)
            try:
                metadata = _parse_metadata(metadata_json)
            except Problem:
                incoming.unlink(missing_ok=True)
                raise

            progress.file_name, progress.storing = metadata.original_filename, True
            record = await run_in_threadpool(
                importer.import_media, incoming, metadata, authentication.user.id, restrictions
            )
        except Problem as problem:  # a refusal for the file itself is kept as a warning for the admins
            await run_in_threadpool(import_failures.record, authentication.user.id, progress.file_name, problem)
            raise

    response.headers["Location"] = f"/api/v1/media/{record.id}"
    return await run_in_threadpool(_media_object, record, restrictions, variants)


@router.post(
    "/bulk-tags",
    summary="Change the tags of photos and videos, one or many; all or nothing",
    description="A rating can be replaced, not taken off: without another it stays, as every photo and video has one.",
    responses=problem_responses(401, 404, 422),
)
def change_tags_of_many(
    changes: BulkTagChanges,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
) -> ChangedMedia:
    media_service.change_tags_of_many(changes.media_ids, changes.add_tags, changes.remove_tags, restrictions)
    records = media_service.get_media_list(list(dict.fromkeys(changes.media_ids)))
    return ChangedMedia(items=_media_objects(records, restrictions, variants))


@router.post(
    "/bulk-delete",
    summary="Delete photos and videos, one or many, all or nothing: hidden at once; an admin can undo it for "
    "some days (7, unless the admin changes it), then it is deleted for good",
    responses=problem_responses(401, 403, 404, 422),
)
def delete_many(
    deletion: BulkDeletion,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    deletions: DeletionsServiceDependency,
) -> DeletedCount:
    """403 delete_not_allowed without the delete permission; 404 if any of them is unknown or hidden for the user."""
    return DeletedCount(deleted=deletions.delete_media(deletion.media_ids, authentication.user, restrictions))


@router.post(
    "/variants",
    summary="Link photos and videos as variants of each other, all or nothing",
    description="Each keeps its own tags. Those that have variants already bring them along.",
    responses=problem_responses(401, 404, 422),
)
def link_variants(
    link: VariantLink,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
) -> VariantList:
    return _variant_list(variants.link(link.media_ids, restrictions), restrictions, media_service, variants)


@router.get(
    "/{media_id}/rotation",
    summary="Whether an image can be turned",
    description="Reads the file, so ask when it matters, not for every image of a list. Videos: never.",
    responses=problem_responses(401, 404, 422),
)
def get_rotation_support(
    media_id: Int64, restrictions: CurrentRestrictions, rotations: RotationServiceDependency
) -> RotationSupport:
    return RotationSupport(supported=rotations.can_rotate(media_id, restrictions))


@router.post(
    "/{media_id}/rotation",
    summary="Turn an image, saved into its file without losing anything",
    description=(
        "JPEG and TIFF get a new EXIF orientation; PNG and BMP have their pixels turned. Other types, "
        "and files that would lose something (an animated PNG, one with 16-bit colours, transparency in some "
        "files): 422 rotation_not_supported; GET tells it beforehand. The response has the new size and the next "
        "`revision`; `sha256` stays the uploaded file's."
    ),
    responses=problem_responses(401, 404, 422),
)
def rotate_media(
    media_id: Int64,
    rotation: Rotation,
    restrictions: CurrentRestrictions,
    rotations: RotationServiceDependency,
    variants: VariantsServiceDependency,
) -> MediaObject:
    return _media_object(rotations.rotate(media_id, rotation.degrees, restrictions), restrictions, variants)


@router.get("/{media_id}", summary="One photo or video", responses=problem_responses(401, 404, 422))
def get_media(
    media_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
) -> MediaObject:
    return _media_object(media_service.get_visible_media(media_id, restrictions), restrictions, variants)


@router.get(
    "/{media_id}/variants",
    summary="The photos and videos linked with this one as variants",
    responses=problem_responses(401, 404, 422),
)
def get_variants(
    media_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
) -> VariantList:
    return _variant_list(variants.variants_of(media_id, restrictions), restrictions, media_service, variants)


@router.post(
    "/{media_id}/variants/first",
    summary="Make this the first of its variants, for everyone",
    description="It goes ahead of all variants you can see. Without other variants, nothing changes.",
    responses=problem_responses(401, 404, 422),
)
def put_variant_first(
    media_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
) -> VariantList:
    return _variant_list(variants.put_first(media_id, restrictions), restrictions, media_service, variants)


@router.post(
    "/{media_id}/variants/unlink",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Take this one out of its variants; the others stay linked",
    description="Without other variants, nothing changes.",
    responses=problem_responses(401, 404, 422),
)
def unlink_variant(
    media_id: Int64, restrictions: CurrentRestrictions, variants: VariantsServiceDependency
) -> None:
    variants.unlink(media_id, restrictions)


@router.get(
    "/{media_id}/tag-counts",
    summary="How many photos and videos have each of this one's tags",
    description="For the viewer's tag pane. The counts are over all media, also ones you cannot see, as in "
    "autocomplete.",
    responses=problem_responses(401, 404, 422),
)
def get_tag_counts(
    media_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    tags: TagsServiceDependency,
) -> TagCountList:
    media = media_service.get_visible_media(media_id, restrictions)
    counts = tags.media_counts(restrictions.visible_tags(media.tags))
    return TagCountList(items=[TagWithCount(tag=str(count.tag), media_count=count.media_count) for count in counts])


@router.get(
    "/{media_id}/file",
    summary="The original file; supports Range and If-None-Match. The token, or a URL from POST /media/{id}/stream",
    response_class=FileResponse,
    responses={
        200: {"content": {"image/*": {}, "video/*": {}}},
        304: {"description": "Not modified"},
        **problem_responses(401, 404),
    },
)
def get_media_file(
    media_id: Int64,
    request: Request,
    restrictions: FileRestrictions,
    media_service: MediaServiceDependency,
    storage: StorageServiceDependency,
    rev: Revision = None,
) -> Response:
    record = media_service.get_visible_media(media_id, restrictions)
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
    "/{media_id}/thumbnail",
    summary="A WebP thumbnail; the longest side is at most `size` pixels",
    response_class=FileResponse,
    responses={
        200: {"content": {"image/webp": {}}},
        304: {"description": "Not modified"},
        **problem_responses(401, 404, 422),
    },
)
def get_media_thumbnail(
    media_id: Int64,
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

    record = media_service.get_visible_media(media_id, restrictions)
    etag = f'"{record.sha256}-{record.revision}-{size}"'
    headers = {"ETag": etag, "Cache-Control": THUMBNAIL_CACHE_CONTROL}
    if _client_has(request, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    source = storage.absolute_path(record.storage_path)
    thumbnail = previews.thumbnail_file(source, record.sha256, size, record.revision, record.duration_ms)
    return FileResponse(thumbnail, media_type="image/webp", headers=headers)


@router.get(
    "/{media_id}/storyboard",
    summary="A video's frames for previews while scrubbing; the first request makes them and may take seconds",
    responses=problem_responses(401, 404, 503),
)
def get_storyboard(
    media_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    storage: StorageServiceDependency,
    previews: PreviewsServiceDependency,
) -> Storyboard:
    record = _visible_video(media_id, restrictions, media_service)
    layout = _storyboard_of(record, storage, previews)
    return Storyboard(**layout.to_json(), sprite=f"/api/v1/media/{record.id}/storyboard/sprite")


@router.get(
    "/{media_id}/storyboard/sprite",
    summary="The storyboard's frames as one WebP image",
    response_class=FileResponse,
    responses={
        200: {"content": {"image/webp": {}}},
        304: {"description": "Not modified"},
        **problem_responses(401, 404, 503),
    },
)
def get_storyboard_sprite(
    media_id: Int64,
    request: Request,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    storage: StorageServiceDependency,
    previews: PreviewsServiceDependency,
) -> Response:
    record = _visible_video(media_id, restrictions, media_service)
    etag = f'"{record.sha256}-storyboard"'
    headers = {"ETag": etag, "Cache-Control": THUMBNAIL_CACHE_CONTROL}  # a video's file never changes
    if _client_has(request, etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    _storyboard_of(record, storage, previews)
    return FileResponse(previews.sprite_path(record.sha256), media_type="image/webp", headers=headers)


@router.post(
    "/{media_id}/stream",
    summary="A URL to stream a video from without the token, for a player that cannot send it",
    responses=problem_responses(401, 404),
)
def create_stream_url(
    media_id: Int64,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    streams: StreamServiceDependency,
) -> StreamUrl:
    record = _visible_video(media_id, restrictions, media_service)
    grant = streams.grant(record.id, authentication.token_id)
    return StreamUrl(url=f"/api/v1/media/{record.id}/file?{grant.query()}", expires_at=grant.expires_at)


def _variant_list(
    media_ids: list[int], restrictions: Restrictions, media_service: MediaService, variants: VariantsService
) -> VariantList:
    return VariantList(items=_media_objects(media_service.get_media_list(media_ids), restrictions, variants))


def _visible_video(media_id: int, restrictions: Restrictions, media_service: MediaService) -> MediaRecord:
    record = media_service.get_visible_media(media_id, restrictions)
    if record.media_kind != "video":
        raise Problem(404, "not_found", "Not a video", "This is an image; only videos have this.")

    return record


def _storyboard_of(record: MediaRecord, storage: StorageService, previews: PreviewsService) -> StoryboardLayout:
    return previews.storyboard(
        storage.absolute_path(record.storage_path), record.sha256, record.duration_ms or 0, record.width, record.height
    )


def _parse_metadata(metadata_json: bytes) -> UploadMetadata:
    try:
        model = UploadMetadataModel.model_validate_json(metadata_json)
    except ValidationError as error:
        raise validation_errors(error.errors(), METADATA_PART) from None

    return UploadMetadata(
        original_filename=model.original_filename,
        file_mtime=model.file_mtime,
        client_sha256=model.client_sha256,
        tags=tuple(model.tags),
    )


def _client_has(request: Request, etag: str) -> bool:
    if_none_match = request.headers.get("if-none-match", "")
    return etag in (tag.strip() for tag in if_none_match.split(",")) or if_none_match.strip() == "*"


def _media_object(record: MediaRecord, restrictions: Restrictions, variants: VariantsService) -> MediaObject:
    [media_object] = _media_objects([record], restrictions, variants)
    return media_object


def _media_objects(
    records: list[MediaRecord], restrictions: Restrictions, variants: VariantsService
) -> list[MediaObject]:
    counts = variants.visible_counts({record.media_id for record in records}, restrictions)
    return [_to_media_object(record, restrictions, counts.get(record.media_id, 0)) for record in records]


def _to_media_object(record: MediaRecord, restrictions: Restrictions, variant_count: int) -> MediaObject:
    base = media_path(record.id)
    rev = revision_query(record.revision)
    return MediaObject(
        id=record.id,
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
        tags=[str(tag) for tag in restrictions.visible_tags(record.tags)],
        auto_tags=[str(tag) for tag in record.auto_tags],
        links=MediaLinks(
            self=base,
            file=f"{base}/file{rev}",
            thumbnail=f"{base}/thumbnail{rev}",
            storyboard=f"{base}/storyboard" if record.media_kind == "video" else None,
        ),
        media_kind=record.media_kind,  # type: ignore[arg-type]
        variant_count=variant_count,
        video=_video_details(record),
    )


def media_path(media_id: int) -> str:
    return f"/api/v1/media/{media_id}"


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
