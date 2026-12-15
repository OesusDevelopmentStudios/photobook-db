# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import (
    CurrentAuthentication,
    CurrentRestrictions,
    MediaServiceDependency,
    PreferencesServiceDependency,
    TagAdminDependency,
    SearchServiceDependency,
)
from photobook_db.api.v1.media import media_path, revision_query
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import problem_responses
from photobook_db.utils.time import as_utc

router = APIRouter(prefix="/albums", tags=["albums"])


class AlbumCover(BaseModel):
    id: int = Field(description="The album's first photo or video, in its order")
    thumbnail: str = Field(description="As in the media object's links; add `size`")


class Album(BaseModel):
    name: str = Field(description="Of its album: tag; search with `album`", examples=["vacation_2015"])
    media_count: int = Field(description="The photos and videos you may see")
    cover: AlbumCover
    last_changed_at: datetime = Field(description="When a photo or video was last added to it")


class AlbumList(BaseModel):
    items: list[Album]


class AlbumRename(BaseModel):
    name: str = Field(min_length=1, max_length=100, description="Without album:", examples=["summer_2025"])


class AlbumName(BaseModel):
    name: str = Field(description="As the tag rules wrote it, e.g. in lowercase")


class AlbumMove(BaseModel):
    media_ids: list[Int64] = Field(min_length=1, max_length=1000, description="In the order they are to have")
    before_media_id: Int64 | None = Field(description="They go just before this one; null: at the end of the album")


@router.get("", summary="Albums, most recently changed first", responses=problem_responses(401, 422))
def list_albums(
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    search: SearchServiceDependency,
    preferences: PreferencesServiceDependency,
    include_hidden: Annotated[
        bool,
        Query(
            description=(
                "Also albums with photos or videos that your hidden-by-default filters match. Deprecated: apps from "
                "0.3.2 on send true; removed in 0.4.0, when nothing is hidden by default any more."
            ),
            deprecated=True,
        ),
    ] = False,
) -> AlbumList:
    hidden_filters = () if include_hidden else tuple(preferences.hidden_filters(authentication.user.id))
    albums = search.albums(restrictions.visible_media_filter(), hidden_filters)
    return AlbumList(
        items=[
            Album(
                name=album.name,
                media_count=album.media_count,
                cover=AlbumCover(
                    id=album.cover_id,
                    thumbnail=f"{media_path(album.cover_id)}/thumbnail{revision_query(album.cover_revision)}",
                ),
                last_changed_at=as_utc(album.last_changed_at),
            )
            for album in albums
        ]
    )


@router.post(
    "/{name}/order",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Move photos and videos within an album; those you cannot see keep their places",
    responses=problem_responses(401, 404, 422),
)
def move_in_album(
    name: str,
    move: AlbumMove,
    restrictions: CurrentRestrictions,
    media_service: MediaServiceDependency,
) -> Response:
    """404 not_found if one of them, or before_media_id, is not in the album or not visible to you."""
    media_service.move_in_album(name, move.media_ids, move.before_media_id, restrictions)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{name}/rename",
    summary="Rename an album for everyone; its order and the items you cannot see go with it",
    responses=problem_responses(401, 404, 409, 422),
)
def rename_album(
    name: str,
    rename: AlbumRename,
    authentication: CurrentAuthentication,
    restrictions: CurrentRestrictions,
    tag_admin: TagAdminDependency,
) -> AlbumName:
    """Any user who sees one of its items. 409 album_exists for a name another album has: albums are never merged
    here."""
    renamed = tag_admin.rename_album(name, rename.name, authentication.user.id, restrictions)
    return AlbumName(name=renamed.name)
