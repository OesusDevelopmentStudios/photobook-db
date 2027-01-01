# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import (
    AlbumLibraryDependency,
    CurrentAuthentication,
    CurrentRestrictions,
    MediaServiceDependency,
)
from photobook_db.api.v1.media import media_path, revision_query
from photobook_db.services.album_library import AlbumMedia, AlbumSort, UserAlbum
from photobook_db.services.albums import ALBUM_NAME_MAX_LENGTH, AUTOMATIC_RATING
from photobook_db.services.search import Order
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import problem_responses
from photobook_db.utils.time import as_utc

router = APIRouter(prefix="/albums", tags=["albums"])

_TAG = "Without album:, unique; its photos and videos have this tag"


class AlbumCover(BaseModel):
    id: int = Field(description="The album's first photo or video, in its order")
    thumbnail: str = Field(description="As in the media object's links; add `size`")


class Album(BaseModel):
    tag: str = Field(description=f"{_TAG}. Search them with `album`", examples=["vacation_2015"])
    name: str = Field(description="As people call it; albums may share one", examples=["Vacation 2015"])
    rating: str | None = Field(
        description="Users with a more open highest rating do not know of the album. null: an empty one, open to all",
        examples=["private"],
    )
    rating_is_chosen: bool = Field(description="False: it is that of its strictest photo or video")
    tags: list[str] = Field(
        description="Its own, of the album namespaces; sorted by namespace, then name", examples=[["category:comic"]]
    )
    media_count: int = Field(description="The photos and videos you may see, as in all below; variants count as one")
    cover: AlbumCover | None = Field(description="null: an empty album")
    taken_from: datetime | None = Field(description="taken_at of the oldest one; null: an empty album")
    taken_to: datetime | None = Field(description="taken_at of the newest one; null: an empty album")
    last_changed_at: datetime = Field(
        description="When a photo or video was last added to it; for an empty one, when it was made"
    )


class AlbumList(BaseModel):
    items: list[Album]


class NewAlbum(BaseModel):
    tag: str = Field(min_length=1, max_length=100, description=_TAG, examples=["vacation_2015"])
    name: str | None = Field(default=None, max_length=ALBUM_NAME_MAX_LENGTH, description="null: made from the tag")
    rating: str | None = Field(default=None, description="null: that of its strictest photo or video")
    tags: list[str] = Field(default=[], max_length=200, examples=[["category:comic"]])


class AlbumChanges(BaseModel):
    """What is left out stays."""

    tag: str | None = Field(
        default=None, min_length=1, max_length=100, description="Its photos and videos get this one instead"
    )
    name: str | None = Field(default=None, max_length=ALBUM_NAME_MAX_LENGTH)
    rating: str | None = Field(default=None, description="null: that of its strictest photo or video")
    add_tags: list[str] = Field(default=[], max_length=200, examples=[["category:comic"]])
    remove_tags: list[str] = Field(default=[], max_length=200, examples=[["general:summer"]])


class BulkAlbumChanges(BaseModel):
    """What is left out stays."""

    albums: list[str] = Field(
        min_length=1, max_length=1000, description="Their tags, without album:", examples=[["vacation_2015", "zoo"]]
    )
    rating: str | None = Field(default=None, description="null: for each, that of its strictest photo or video")
    add_tags: list[str] = Field(default=[], max_length=200, examples=[["category:comic"]])
    remove_tags: list[str] = Field(default=[], max_length=200, examples=[["general:summer"]])


class AlbumMove(BaseModel):
    media_ids: list[Int64] = Field(min_length=1, max_length=1000, description="In the order they are to have")
    before_media_id: Int64 | None = Field(description="They go just before this one; null: at the end of the album")


@router.get("", summary="Albums with photos or videos you may see", responses=problem_responses(400, 401, 422))
def list_albums(
    restrictions: CurrentRestrictions,
    album_library: AlbumLibraryDependency,
    q: Annotated[
        str,
        Query(
            max_length=2000,
            description="As for media, but over the album tags and the album's authors and rating. Text in quotes "
            "without namespace finds a part of an album's name, or with a * after it how the name starts: "
            '"Summer trip"; a date finds albums with photos or videos around that time.',
            examples=['category:comic summer "trip to"'],
        ),
    ] = "",
    sort: Annotated[AlbumSort, Query(description="taken_at: by the oldest photo or video")] = AlbumSort.LAST_CHANGED,
    order: Annotated[Order | None, Query(description="Without it: asc for name, desc for the others")] = None,
) -> AlbumList:
    return AlbumList(items=[_album(album) for album in album_library.list_albums(restrictions, q, sort, order)])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Make an album; it is listed once a photo or video has its tag",
    responses=problem_responses(401, 409, 422),
)
def create_album(new: NewAlbum, restrictions: CurrentRestrictions, album_library: AlbumLibraryDependency) -> Album:
    """409 album_exists if an album has that tag already."""
    return _album(album_library.create(new.tag, new.name, new.rating, new.tags, restrictions))


@router.post(
    "/bulk-change",
    summary="Change the rating and tags of albums, one or many, for everyone; all or nothing",
    responses=problem_responses(401, 404, 422),
)
def change_albums(
    changes: BulkAlbumChanges, restrictions: CurrentRestrictions, album_library: AlbumLibraryDependency
) -> AlbumList:
    """404 if any of them is unknown or hidden for you. A rating must leave you all of them."""
    changed = album_library.change_many(
        changes.albums, restrictions, _wanted_rating(changes), changes.add_tags, changes.remove_tags
    )
    return AlbumList(items=[_album(album) for album in changed])


@router.get("/{tag}", summary="One album, also an empty one", responses=problem_responses(401, 404, 422))
def get_album(tag: str, restrictions: CurrentRestrictions, album_library: AlbumLibraryDependency) -> Album:
    return _album(album_library.album(tag, restrictions))


@router.patch("/{tag}", summary="Change an album for everyone", responses=problem_responses(401, 404, 409, 422))
def change_album(
    tag: str,
    changes: AlbumChanges,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    album_library: AlbumLibraryDependency,
) -> Album:
    """Anyone who sees it may, all or nothing. A new tag keeps the order and takes along the photos and videos you
    cannot see. 409 album_exists for one another album has: albums are never merged here. A rating must leave you
    the album."""
    changed = album_library.change(
        tag,
        restrictions,
        authentication.user.id,
        new_tag=changes.tag,
        name=changes.name,
        rating=_wanted_rating(changes),
        add_tags=changes.add_tags,
        remove_tags=changes.remove_tags,
    )
    return _album(changed)


@router.post(
    "/{tag}/order",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Move photos and videos within an album; those you cannot see keep their places",
    responses=problem_responses(401, 404, 422),
)
def move_in_album(
    tag: str,
    move: AlbumMove,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
) -> Response:
    """404 not_found if one of them, or before_media_id, is not in the album or not visible to you."""
    media_service.move_in_album(tag, move.media_ids, move.before_media_id, restrictions)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _wanted_rating(changes: AlbumChanges | BulkAlbumChanges) -> str | None:
    """As the services take it: None keeps the rating"""
    if changes.rating is None and "rating" in changes.model_fields_set:
        return AUTOMATIC_RATING

    return changes.rating


def _album(album: UserAlbum) -> Album:
    details, media = album.details, album.media
    return Album(
        tag=details.tag,
        name=details.name,
        rating=details.rating,
        rating_is_chosen=details.rating_is_chosen,
        tags=[str(tag) for tag in details.tags],
        media_count=0 if media is None else media.count,
        cover=None if media is None else _cover(media),
        taken_from=None if media is None else media.taken_from,
        taken_to=None if media is None else media.taken_to,
        last_changed_at=as_utc(details.created_at if media is None else media.last_added_at),
    )


def _cover(media: AlbumMedia) -> AlbumCover:
    thumbnail = f"{media_path(media.cover_id)}/thumbnail{revision_query(media.cover_revision)}"
    return AlbumCover(id=media.cover_id, thumbnail=thumbnail)
