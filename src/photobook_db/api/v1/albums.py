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
from photobook_db.api.v1.items import item_path, revision_query
from photobook_db.services.album_library import AlbumLabel as NeededLabel
from photobook_db.services.album_library import AlbumMedia, AlbumSort, UserAlbum
from photobook_db.services.albums import ALBUM_NAME_MAX_LENGTH, AUTOMATIC_AUTHORS, AUTOMATIC_RATING, AuthorChoice
from photobook_db.services.search import Order
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import problem_responses
from photobook_db.utils.time import as_utc

router = APIRouter(prefix="/albums", tags=["albums"])

_TAG = "Without album:, unique; its photos and videos have this tag"
_CHOSEN_AUTHORS = "null: those of its photos and videos; an empty list: none"


class AlbumCover(BaseModel):
    id: int = Field(description="The variant to show of the album's first photo or video, in its order")
    thumbnail: str = Field(description="As in the variant's links; add `size`")


class AlbumLabel(BaseModel):
    """What to show with the name to tell it from the other albums of that name you see: no more than it takes."""

    authors: list[str] = Field(examples=[["sample_artist"]])
    year: int | None = Field(description="That of its oldest photo or video", examples=[2015])
    category: str | None = Field(examples=["comic"])


class Album(BaseModel):
    id: int = Field(description="Stays when it is renamed. Search its photos and videos with `album`")
    tag: str = Field(description=_TAG, examples=["vacation_2015"])
    name: str = Field(description="As people call it; albums may share one", examples=["Vacation 2015"])
    label: AlbumLabel
    looks_like: list[int] = Field(
        description="Other albums you see with the same name, authors, year and category: merge them, or say that they "
        "are distinct"
    )
    authors: list[str] = Field(description="Without author:, sorted", examples=[["sample_artist"]])
    authors_are_chosen: bool = Field(description="False: they are those of its photos and videos you may see")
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
    authors: list[str] | None = Field(default=None, max_length=200, description=_CHOSEN_AUTHORS)
    rating: str | None = Field(default=None, description="null: that of its strictest photo or video")
    tags: list[str] = Field(default=[], max_length=200, examples=[["category:comic"]])


class AlbumChanges(BaseModel):
    """What is left out stays."""

    tag: str | None = Field(
        default=None, min_length=1, max_length=100, description="Its photos and videos get this one instead"
    )
    name: str | None = Field(default=None, max_length=ALBUM_NAME_MAX_LENGTH)
    authors: list[str] | None = Field(default=None, max_length=200, description=_CHOSEN_AUTHORS)
    rating: str | None = Field(default=None, description="null: that of its strictest photo or video")
    add_tags: list[str] = Field(default=[], max_length=200, examples=[["category:comic"]])
    remove_tags: list[str] = Field(default=[], max_length=200, examples=[["general:summer"]])


class BulkAlbumChanges(BaseModel):
    """What is left out stays."""

    album_ids: list[Int64] = Field(min_length=1, max_length=1000)
    rating: str | None = Field(default=None, description="null: for each, that of its strictest photo or video")
    add_tags: list[str] = Field(default=[], max_length=200, examples=[["category:comic"]])
    remove_tags: list[str] = Field(default=[], max_length=200, examples=[["general:summer"]])


class OtherAlbum(BaseModel):
    other_id: Int64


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
    authors = None if new.authors is None else AuthorChoice(tuple(new.authors))
    return _album(album_library.create(new.tag, new.name, new.rating, new.tags, restrictions, authors))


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
        changes.album_ids, restrictions, _wanted_rating(changes), changes.add_tags, changes.remove_tags
    )
    return AlbumList(items=[_album(album) for album in changed])


@router.get("/{album_id}", summary="One album, also an empty one", responses=problem_responses(401, 404, 422))
def get_album(album_id: Int64, restrictions: CurrentRestrictions, album_library: AlbumLibraryDependency) -> Album:
    return _album(album_library.album(album_id, restrictions))


@router.patch("/{album_id}", summary="Change an album for everyone", responses=problem_responses(401, 404, 409, 422))
def change_album(
    album_id: Int64,
    changes: AlbumChanges,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    album_library: AlbumLibraryDependency,
) -> Album:
    """Anyone who sees it may, all or nothing. A new tag keeps the order and takes along the photos and videos you
    cannot see. 409 album_exists for one another album has: see merge. A rating must leave you the album.
    Authors you may not see stay beside those you choose."""
    changed = album_library.change(
        album_id,
        restrictions,
        authentication.user.id,
        new_tag=changes.tag,
        name=changes.name,
        rating=_wanted_rating(changes),
        add_tags=changes.add_tags,
        remove_tags=changes.remove_tags,
        authors=_wanted_authors(changes),
    )
    return _album(changed)


@router.post(
    "/{album_id}/merge",
    summary="Merge another album into this one, for everyone",
    responses=problem_responses(401, 404, 409, 422),
)
def merge_albums(
    album_id: Int64,
    other: OtherAlbum,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    album_library: AlbumLibraryDependency,
) -> Album:
    """The other one's photos and videos go to the end, also those you cannot see, and its tags are added. This one
    keeps its name, category and chosen authors; of chosen ratings the stricter one counts. 409 album_too_strict if you
    would not see the album any more."""
    return _album(album_library.merge(album_id, other.other_id, restrictions, authentication.user.id))


@router.post(
    "/{album_id}/distinct",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Say for everyone that two albums are not the same, though they look so",
    responses=problem_responses(401, 404, 422),
)
def keep_both_albums(
    album_id: Int64, other: OtherAlbum, restrictions: CurrentRestrictions, album_library: AlbumLibraryDependency
) -> Response:
    """Neither is in the other's looks_like any more, until one of them is merged or deleted."""
    album_library.keep_both(album_id, other.other_id, restrictions)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{album_id}/order",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Move photos and videos within an album; those you cannot see keep their places",
    responses=problem_responses(401, 404, 422),
)
def move_in_album(
    album_id: Int64,
    move: AlbumMove,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
) -> Response:
    """404 not_found if one of them, or before_media_id, is not in the album or not visible to you."""
    media_service.move_in_album(album_id, move.media_ids, move.before_media_id, restrictions)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _wanted_rating(changes: AlbumChanges | BulkAlbumChanges) -> str | None:
    """As the services take it: None keeps the rating"""
    if changes.rating is None and "rating" in changes.model_fields_set:
        return AUTOMATIC_RATING

    return changes.rating


def _wanted_authors(changes: AlbumChanges) -> AuthorChoice | None:
    """As the services take it: None keeps the authors"""
    if "authors" not in changes.model_fields_set:
        return None

    return AUTOMATIC_AUTHORS if changes.authors is None else AuthorChoice(tuple(changes.authors))


def _album(album: UserAlbum) -> Album:
    details, media = album.details, album.media
    return Album(
        id=details.id,
        tag=details.tag,
        name=details.name,
        label=album_label(album.label),
        looks_like=list(album.looks_like),
        authors=list(album.authors),
        authors_are_chosen=details.chosen_authors is not None,
        rating=details.rating,
        rating_is_chosen=details.rating_is_chosen,
        tags=[str(tag) for tag in details.tags],
        media_count=0 if media is None else media.count,
        cover=None if media is None else _cover(media),
        taken_from=None if media is None else media.taken_from,
        taken_to=None if media is None else media.taken_to,
        last_changed_at=as_utc(details.created_at if media is None else media.last_added_at),
    )


def album_label(label: NeededLabel) -> AlbumLabel:
    return AlbumLabel(authors=list(label.authors), year=label.year, category=label.category)


def _cover(media: AlbumMedia) -> AlbumCover:
    thumbnail = f"{item_path(media.cover_id)}/thumbnail{revision_query(media.cover_revision)}"
    return AlbumCover(id=media.cover_id, thumbnail=thumbnail)
