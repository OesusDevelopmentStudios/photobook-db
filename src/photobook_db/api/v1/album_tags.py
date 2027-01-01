# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The albums' own tags. They are apart from the photos' and videos', and so are their namespaces."""

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import (
    AlbumLibraryDependency,
    AlbumsServiceDependency,
    CurrentAuthentication,
    CurrentRestrictions,
)
from photobook_db.utils.problems import problem_responses

router = APIRouter(tags=["albums"])


class AlbumTag(BaseModel):
    tag: str = Field(examples=["category:comic"])
    album_count: int = Field(description="The albums you see with this tag")


class AlbumTagList(BaseModel):
    items: list[AlbumTag]


class AlbumNamespaceDetails(BaseModel):
    name: str
    single_value: bool = Field(description="An album has at most one tag in this namespace")
    is_builtin: bool = Field(description="Built-in namespaces cannot be deleted")
    user_editable: bool = Field(description="False: the server alone sets its tags")
    allowed_values: list[str] | None = Field(
        description="The only names its tags may have. null: any", examples=[["comic", "portfolio"]]
    )


class AlbumNamespaceList(BaseModel):
    items: list[AlbumNamespaceDetails]


@router.get("/album-tags", summary="Tags of the albums you see, most used first", responses=problem_responses(401, 422))
def list_album_tags(
    restrictions: CurrentRestrictions,
    album_library: AlbumLibraryDependency,
    prefix: Annotated[str, Query(max_length=200, description="May include a namespace: category:co")] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    for_search: Annotated[
        bool, Query(description="What GET /albums searches by: also the albums' authors and ratings")
    ] = False,
) -> AlbumTagList:
    counts = album_library.tag_counts(restrictions, prefix, for_search)[:limit]
    return AlbumTagList(items=[AlbumTag(tag=str(count.tag), album_count=count.album_count) for count in counts])


@router.get("/album-namespaces", summary="The namespaces of the albums' tags", responses=problem_responses(401))
def list_album_namespaces(authentication: CurrentAuthentication, albums: AlbumsServiceDependency) -> AlbumNamespaceList:
    return AlbumNamespaceList(
        items=[
            AlbumNamespaceDetails(
                name=namespace.name,
                single_value=namespace.single_value,
                is_builtin=namespace.is_builtin,
                user_editable=namespace.user_editable,
                allowed_values=None if namespace.allowed_values is None else list(namespace.allowed_values),
            )
            for namespace in albums.namespaces()
        ]
    )
