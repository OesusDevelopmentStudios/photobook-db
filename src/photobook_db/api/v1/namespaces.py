# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""/namespaces: the part before ':' in a tag, e.g. 'author' in 'author:sample_artist'."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from photobook_db.api.v1.dependencies import CurrentAuthentication, TagsServiceDependency
from photobook_db.services.tags import NamespaceInfo
from photobook_db.utils.problems import problem_responses

router = APIRouter(prefix="/namespaces", tags=["namespaces"])


class NamespaceDetails(BaseModel):
    name: str
    single_value: bool = Field(description="A photo or video has at most one tag in this namespace")
    is_builtin: bool = Field(description="Built-in namespaces cannot be deleted")
    in_path_template: bool = Field(description="Its tags form folder names in the library")
    user_editable: bool = Field(description="False: the server alone sets its tags (meta); users cannot change them")
    allowed_values: list[str] | None = Field(
        description="The only names its tags may have, e.g. the rating values; null: any",
        examples=[["public", "private"]],
    )


class NamespaceList(BaseModel):
    items: list[NamespaceDetails]


@router.get("", summary="All namespaces", responses=problem_responses(401))
def list_namespaces(_user: CurrentAuthentication, tags: TagsServiceDependency) -> NamespaceList:
    return NamespaceList(items=[_namespace_details(namespace) for namespace in tags.list_namespaces()])


def _namespace_details(namespace: NamespaceInfo) -> NamespaceDetails:
    return NamespaceDetails(
        name=namespace.name,
        single_value=namespace.single_value,
        is_builtin=namespace.is_builtin,
        in_path_template=namespace.in_path_template,
        user_editable=namespace.user_editable,
        allowed_values=None if namespace.allowed_values is None else list(namespace.allowed_values),
    )
