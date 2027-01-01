# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The authors and categories a photo or video may have"""

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import CurrentRestrictions, TagsServiceDependency
from photobook_db.services.tags import AUTHOR_NAMESPACE, CATEGORY_NAMESPACE, TagCount, TagName
from photobook_db.utils.problems import problem_responses

router = APIRouter(tags=["media"])


class NameWithCount(BaseModel):
    name: str = Field(examples=["sample_artist"])
    media_count: int = Field(
        description="All photos and videos with it, each variant as one, also ones the user cannot see"
    )


class AuthorList(BaseModel):
    items: list[NameWithCount]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null on the last page")


class CategoryList(BaseModel):
    items: list[NameWithCount]


@router.get(
    "/authors", summary="Authors starting with a prefix, most used first", responses=problem_responses(401, 422)
)
def list_authors(
    restrictions: CurrentRestrictions,
    tags: TagsServiceDependency,
    prefix: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=500, description="next_cursor of the previous page")] = None,
) -> AuthorList:
    is_hidden = restrictions.is_tag_hidden if restrictions.active else None
    page = tags.tag_page(prefix, AUTHOR_NAMESPACE, limit, is_hidden, cursor)
    return AuthorList(items=_with_counts(page.items), next_cursor=page.next_cursor)


@router.get("/categories", summary="The categories you may give", responses=problem_responses(401))
def list_categories(restrictions: CurrentRestrictions, tags: TagsServiceDependency) -> CategoryList:
    """In the order an admin added them, as only an admin does."""
    categories = [TagName(CATEGORY_NAMESPACE, name) for name in tags.fixed_values()[CATEGORY_NAMESPACE]]
    return CategoryList(items=_with_counts(tags.media_counts(restrictions.visible_tags(categories))))


def _with_counts(counts: list[TagCount]) -> list[NameWithCount]:
    return [NameWithCount(name=count.tag.name, media_count=count.media_count) for count in counts]
