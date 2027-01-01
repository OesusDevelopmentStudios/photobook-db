# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from fastapi import APIRouter
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import CurrentRestrictions, TagsServiceDependency
from photobook_db.services.access import Restrictions
from photobook_db.services.tags import SHARED_NAMESPACES, NamespaceInfo, TagName
from photobook_db.utils.problems import problem_responses

router = APIRouter(prefix="/namespaces", tags=["namespaces"])


class NamespaceDetails(BaseModel):
    name: str
    single_value: bool = Field(description="A photo or video has at most one tag in this namespace")
    is_builtin: bool = Field(description="Built-in namespaces cannot be deleted")
    in_path_template: bool = Field(description="Its tags form folder names in the library")
    user_editable: bool = Field(description="False: the server alone sets its tags (meta); users cannot change them")
    allowed_values: list[str] | None = Field(
        description="The only names its tags may have, of those you may give; ratings the most open first. null: any",
        examples=[["public", "private"]],
    )


class NamespaceList(BaseModel):
    items: list[NamespaceDetails]


@router.get("", summary="The namespaces of tags", responses=problem_responses(401))
def list_namespaces(restrictions: CurrentRestrictions, tags: TagsServiceDependency) -> NamespaceList:
    """Not author and category, which only a search names like tags."""
    namespaces = [one for one in tags.list_namespaces() if one.name not in SHARED_NAMESPACES]
    return NamespaceList(items=[_namespace_details(namespace, restrictions) for namespace in namespaces])


def _namespace_details(namespace: NamespaceInfo, restrictions: Restrictions) -> NamespaceDetails:
    allowed_values = None
    if namespace.allowed_values is not None:
        allowed_values = [
            name for name in namespace.allowed_values if not restrictions.is_tag_hidden(TagName(namespace.name, name))
        ]

    return NamespaceDetails(
        name=namespace.name,
        single_value=namespace.single_value,
        is_builtin=namespace.is_builtin,
        in_path_template=namespace.in_path_template,
        user_editable=namespace.user_editable,
        allowed_values=allowed_values,
    )
