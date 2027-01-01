# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import CurrentRestrictions, SearchServiceDependency, TagsServiceDependency
from photobook_db.services.search import REFUSED_NAMESPACES
from photobook_db.services.tags import SHARED_NAMESPACES
from photobook_db.utils.problems import problem_responses

router = APIRouter(prefix="/tags", tags=["tags"])


class TagWithCount(BaseModel):
    tag: str = Field(examples=["character:hero"])
    media_count: int = Field(
        description="All photos and videos with this tag, also ones the user cannot see; of meta:in_album and "
        "meta:has_variants those a search finds"
    )


class TagList(BaseModel):
    items: list[TagWithCount]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null on the last page")


@router.get("", summary="Tags starting with a prefix, most used first", responses=problem_responses(401, 422))
def list_tags(
    restrictions: CurrentRestrictions,
    tags: TagsServiceDependency,
    search: SearchServiceDependency,
    prefix: Annotated[
        str,
        Query(max_length=200, description="May include a namespace: character:he; after a name, an owner's: hero@st"),
    ] = "",
    namespace: Annotated[str | None, Query(max_length=100, description="Only this namespace")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=500, description="next_cursor of the previous page")] = None,
    for_search: Annotated[
        bool,
        Query(description="What GET /media searches by: also author:, category:, meta:in_album, meta:has_variants"),
    ] = False,
) -> TagList:
    is_hidden = restrictions.is_tag_hidden if restrictions.active else None
    left_out, more = SHARED_NAMESPACES, None
    if for_search:
        left_out = REFUSED_NAMESPACES
        more = search.search_only_tags(restrictions.visible_media_filter(), restrictions.hidden_albums)

    page = tags.tag_page(prefix, namespace, limit, is_hidden, cursor, left_out=left_out, more=more)
    items = [TagWithCount(tag=str(match.tag), media_count=match.media_count) for match in page.items]
    return TagList(items=items, next_cursor=page.next_cursor)
