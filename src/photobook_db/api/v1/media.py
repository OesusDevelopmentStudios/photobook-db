# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, ValidationError

from photobook_db.api.v1._upload_receiver import METADATA_PART, receive_upload
from photobook_db.api.v1.albums import AlbumLabel, album_label
from photobook_db.api.v1.dependencies import (
    AlbumLibraryDependency,
    CurrentAuthentication,
    CurrentRestrictions,
    DeletionsServiceDependency,
    MediaServiceDependency,
    ImporterServiceDependency,
    ImportFailuresDependency,
    UploadsInProgressDependency,
    SearchServiceDependency,
    TagsServiceDependency,
    VariantsServiceDependency,
)
from photobook_db.api.v1.items import Item, item_path, to_item
from photobook_db.services.access import Restrictions
from photobook_db.services.album_library import AlbumLibrary
from photobook_db.services.media import MediaRecord, VariantsService
from photobook_db.services.importer import UploadMetadata
from photobook_db.services.search import DEFAULT_LIMIT, MAX_LIMIT, MediaKind, Order, SearchRequest, Sort
from photobook_db.services.tags import AUTHOR_NAMESPACE, CATEGORY_NAMESPACE, TagsService
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem, problem_responses, validation_errors

router = APIRouter(prefix="/media", tags=["media"])

SearchText = Annotated[
    str,
    Query(
        max_length=2000,
        description="Search query, e.g. category:artwork -rating:private. Text in quotes may have spaces. Not by "
        "album, but meta:in_album finds what is in one you may see, meta:has_variants what has variants you may see",
    ),
]
AlbumId = Annotated[Int64 | None, Query(description="Only this album's media; none if you do not see the album")]
MediaKindFilter = Annotated[MediaKind | None, Query(description="Only images or only videos; left out: both")]


class MediaAlbum(BaseModel):
    id: int
    name: str
    label: AlbumLabel


class Media(BaseModel):
    """A photo or video with all its variants, which share its authors, category and albums"""

    id: int
    authors: list[str] = Field(description="Without author:, sorted", examples=[["sample_artist"]])
    category: str | None = Field(description="Without category:", examples=["photo"])
    albums: list[MediaAlbum] = Field(description="Those you see, by name")
    variant_count: int = Field(description="How many variants you can see, at least 1")
    shown: Item = Field(
        description="The variant to show for it: the first you can see; in a search, the first that it finds"
    )


class MediaWithVariants(Media):
    variants: list[Item] = Field(description="All you can see, in their order")


class MediaList(BaseModel):
    items: list[Media]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null on the last page")
    total: int | None = Field(
        description="All the search finds, over all its pages, variants as one; on the first page only"
    )


class BulkMediaChanges(BaseModel):
    """What is left out stays."""

    media_ids: list[Int64] = Field(min_length=1, max_length=1000)
    add_authors: list[str] = Field(default=[], max_length=200, examples=[["sample_artist"]])
    remove_authors: list[str] = Field(default=[], max_length=200)
    category: str | None = Field(default=None, description="null: none any more", examples=["photo"])
    add_album_ids: list[Int64] = Field(
        default=[], max_length=200, description="They go to the end of each; an album they are in keeps their place"
    )
    remove_album_ids: list[Int64] = Field(default=[], max_length=200)


class ChangedMedia(BaseModel):
    items: list[Media] = Field(description="Every one of the request, in its order, with the first variant you see")


class BulkDeletion(BaseModel):
    media_ids: list[Int64] = Field(min_length=1, max_length=1000)


class DeletedCount(BaseModel):
    deleted: int = Field(description="How many photos and videos, each variant you can see as one")


class MediaLink(BaseModel):
    media_ids: list[Int64] = Field(
        min_length=2, max_length=1000, description="The variants of the first one come first, then the next one's"
    )


class VariantOrder(BaseModel):
    item_ids: list[Int64] = Field(
        min_length=1, max_length=1000, description="All its variants that you can see, in their new order"
    )


class UploadMetadataModel(BaseModel):
    original_filename: str = Field(min_length=1, max_length=255, examples=["IMG_2041.jpg"])
    file_mtime: datetime | None = Field(default=None, description="The original file's modification time")
    client_sha256: str | None = Field(default=None, pattern="^[0-9a-fA-F]{64}$")
    authors: list[str] = Field(default=[], max_length=200)
    category: str | None = None
    album_ids: list[Int64] = Field(default=[], max_length=200)
    tags: list[str] = Field(default=[], max_length=200)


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
                        "description": "JSON: original_filename, file_mtime?, client_sha256?, authors?, category?, "
                        "album_ids?, tags?",
                        "example": '{"original_filename": "IMG_2041.jpg", "category": "photo", "tags": ["summer"]}',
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
    album_library: AlbumLibraryDependency,
    q: SearchText = "",
    sort: Annotated[Sort, Query(description="album: the order media were added to `album`; needs it")] = Sort.TAKEN_AT,
    order: Annotated[Order, Query(description="Ignored for sort=random and sort=album")] = Order.DESC,
    seed: Annotated[Int64 | None, Query(description="Required for sort=random: same seed, same order")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=500, description="next_cursor of the previous page")] = None,
    album: AlbumId = None,
    media_kind: MediaKindFilter = None,
    media_id: Annotated[
        Int64 | None, Query(description="Only this one, if the search finds it: which variant it then shows")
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
        media_id=media_id,
    )
    visible_media = restrictions.visible_media_filter()
    hidden_albums = restrictions.hidden_albums
    page = search.search(request, visible_media, hidden_albums)
    total = None
    if cursor is None:
        total = search.count(q, visible_media, album, media_kind, hidden_albums, media_id)

    return MediaList(
        items=_media_shown_by(media_service.get_media_list(page.item_ids), restrictions, variants, album_library),
        next_cursor=page.next_cursor,
        total=total,
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Upload one photo or video",
    responses=problem_responses(401, 404, 409, 413, 415, 422),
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
    tags: TagsServiceDependency,
    album_library: AlbumLibraryDependency,
) -> Item:
    """404 not_found if one of the albums is unknown or hidden for you."""
    # Async only to stream the file in; the database and the files are used from the thread pool.
    incoming = await run_in_threadpool(importer.new_incoming_path)
    largest = await run_in_threadpool(importer.largest_upload_bytes)
    with uploads.track(authentication.user.id) as progress:  # shown to the admins meanwhile
        try:
            # The importer checks the limit for the kind of file once it knows what the file is.
            metadata_json = await receive_upload(request, incoming, largest, progress)
            try:
                metadata = await run_in_threadpool(
                    _parse_metadata, metadata_json, restrictions, tags, album_library
                )
            except Exception:
                incoming.unlink(missing_ok=True)
                raise

            progress.file_name, progress.storing = metadata.original_filename, True
            record = await run_in_threadpool(
                importer.import_media, incoming, metadata, authentication.user.id, restrictions
            )
        except Problem as problem:  # a refusal for the file itself is kept as a warning for the admins
            await run_in_threadpool(import_failures.record, authentication.user.id, progress.file_name, problem)
            raise

    response.headers["Location"] = item_path(record.id)
    return await run_in_threadpool(to_item, record)


@router.post(
    "/bulk-change",
    summary="Change the authors, category and albums of photos and videos, one or many; all or nothing",
    responses=problem_responses(401, 404, 422),
)
def change_many(
    changes: BulkMediaChanges,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
    tags: TagsServiceDependency,
    album_library: AlbumLibraryDependency,
) -> ChangedMedia:
    """All their variants have these together. An author nobody has yet is made; a category must be one of GET
    /categories. 404 if one of the photos, videos or albums is unknown or hidden for you. An album goes with its last
    photo or video."""
    removed = _shared_tags(changes.remove_authors, None, changes.remove_album_ids, restrictions, album_library)
    if changes.category is None and "category" in changes.model_fields_set:
        removed += [f"{CATEGORY_NAMESPACE}:{name}" for name in tags.fixed_values()[CATEGORY_NAMESPACE]]

    added = _shared_tags(changes.add_authors, changes.category, changes.add_album_ids, restrictions, album_library)
    media_service.change_media(changes.media_ids, added, removed, restrictions)
    shown = variants.first_variants(changes.media_ids, restrictions)
    return ChangedMedia(
        items=_media_shown_by(media_service.get_media_list(shown), restrictions, variants, album_library)
    )


@router.post(
    "/bulk-delete",
    summary="Delete photos and videos with all their variants, one or many, all or nothing",
    responses=problem_responses(401, 403, 404, 422),
)
def delete_many(
    deletion: BulkDeletion,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    deletions: DeletionsServiceDependency,
) -> DeletedCount:
    """Hidden at once; an admin can undo it for some days (7, unless the admin changes it), then it is deleted for good.
    403 delete_not_allowed without the delete permission; 404 if any of them is unknown or hidden for the user."""
    return DeletedCount(deleted=deletions.delete_whole_media(deletion.media_ids, authentication.user, restrictions))


@router.post(
    "/link",
    summary="Make photos and videos variants of each other, all or nothing",
    description="They become one, in all their albums, with the first one's variants first; each variant keeps its "
    "own tags. One without authors gets the others', and so with the category. If they differ in these: 409 "
    "variants_differ, whose `namespaces` names what differs, `author` or `category` or both.",
    responses=problem_responses(401, 404, 409, 422),
)
def link_media(
    link: MediaLink,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
    album_library: AlbumLibraryDependency,
) -> MediaWithVariants:
    linked = media_service.get_media_list(variants.link_media(link.media_ids, restrictions))
    return _with_variants(linked, restrictions, variants, album_library)


@router.get(
    "/{media_id}", summary="One photo or video with its variants", responses=problem_responses(401, 404, 422)
)
def get_media(
    media_id: Int64,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
    variants: VariantsServiceDependency,
    album_library: AlbumLibraryDependency,
) -> MediaWithVariants:
    records = media_service.get_media_list(variants.variants_of(media_id, restrictions))
    return _with_variants(records, restrictions, variants, album_library)


@router.post(
    "/{media_id}/order",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Order its variants, for everyone",
    description="The first one is shown for it. 409 variants_changed if `item_ids` are not exactly the variants you "
    "can see, as when another was linked meanwhile.",
    responses=problem_responses(401, 404, 409, 422),
)
def order_variants(
    media_id: Int64, order: VariantOrder, restrictions: CurrentRestrictions, variants: VariantsServiceDependency
) -> None:
    variants.set_order(media_id, order.item_ids, restrictions)


def _shared_tags(
    authors: list[str],
    category: str | None,
    album_ids: list[int],
    restrictions: Restrictions,
    album_library: AlbumLibrary,
) -> list[str]:
    """As the services name what a media's variants have together"""
    return [
        *(f"{AUTHOR_NAMESPACE}:{name}" for name in authors),
        *([] if category is None else [f"{CATEGORY_NAMESPACE}:{category}"]),
        *album_library.tags_of(album_ids, restrictions),
    ]


def _parse_metadata(
    metadata_json: bytes, restrictions: Restrictions, tags: TagsService, album_library: AlbumLibrary
) -> UploadMetadata:
    try:
        model = UploadMetadataModel.model_validate_json(metadata_json)
    except ValidationError as error:
        raise validation_errors(error.errors(), METADATA_PART) from None

    tags.check_of_one_variant(model.tags)
    shared = _shared_tags(model.authors, model.category, model.album_ids, restrictions, album_library)
    return UploadMetadata(
        original_filename=model.original_filename,
        file_mtime=model.file_mtime,
        client_sha256=model.client_sha256,
        tags=(*model.tags, *shared),
    )


def _with_variants(
    records: list[MediaRecord], restrictions: Restrictions, variants: VariantsService, album_library: AlbumLibrary
) -> MediaWithVariants:
    """records: all of one media the user sees, in their order"""
    [media] = _media_shown_by(records[:1], restrictions, variants, album_library)
    return MediaWithVariants(**dict(media), variants=[to_item(record) for record in records])


def _media_shown_by(
    records: list[MediaRecord], restrictions: Restrictions, variants: VariantsService, album_library: AlbumLibrary
) -> list[Media]:
    """records: one of each media, which the user sees"""
    media_ids = [record.media_id for record in records]
    counts = variants.visible_counts(media_ids, restrictions)
    albums = album_library.albums_of(media_ids, restrictions)
    return [
        Media(
            id=record.media_id,
            authors=_names_in(record, AUTHOR_NAMESPACE),
            category=next(iter(_names_in(record, CATEGORY_NAMESPACE)), None),
            albums=[
                MediaAlbum(id=album.id, name=album.name, label=album_label(album.label))
                for album in albums.get(record.media_id, [])
            ],
            variant_count=counts.get(record.media_id, 1),  # 1: it was deleted since it was found
            shown=to_item(record),
        )
        for record in records
    ]


def _names_in(record: MediaRecord, namespace: str) -> list[str]:
    return [tag.name for tag in record.tags if tag.namespace == namespace]
