# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict, Field

from photobook_db.api.v1.dependencies import AccessServiceDependency, AuthServiceDependency, CurrentAdmin
from photobook_db.services.auth import PASSWORD_MAX_LENGTH, Role, UserInfo
from photobook_db.utils.problems import problem_responses
from photobook_db.utils.time import as_utc

router = APIRouter(prefix="/admin", tags=["admin"])


class UserDetails(BaseModel):
    id: int
    username: str
    role: Role
    max_rating: str | None = Field(description="Sees this rating and the more open ones; null: every rating")
    restricted_tags: list[str] = Field(description="Tags this user may not see or give; [] if none")
    restrictions_active: bool = Field(description="False for admins: they are never restricted")
    may_delete_media: bool = Field(description="May delete any photo or video this user can see")
    created_at: datetime


RESTRICTED_TAGS_DESCRIPTION = "Tags, e.g. general:draft, or '*' at the end for many, e.g. character:*; no ratings"


class NewUser(BaseModel):
    """Always a standard user: the server has one admin account, made by the setup."""

    model_config = ConfigDict(extra="forbid")  # a client that sends "role" must fail, not silently get a standard user

    username: str = Field(max_length=100)
    password: str = Field(max_length=PASSWORD_MAX_LENGTH)
    max_rating: str | None = Field(
        default=None, max_length=100, description="The highest rating the user sees; null: every rating",
        examples=["public"],
    )
    restricted_tags: list[str] = Field(default=[], max_length=100, description=RESTRICTED_TAGS_DESCRIPTION)
    may_delete_media: bool = Field(default=False, description="May delete any photo or video this user can see")


@router.post(
    "/users",
    status_code=status.HTTP_201_CREATED,
    summary="Create a user account",
    responses=problem_responses(401, 403, 409, 422),
)
def create_user(
    new_user: NewUser, _admin: CurrentAdmin, auth: AuthServiceDependency, access: AccessServiceDependency
) -> UserDetails:
    user = auth.create_user(
        new_user.username,
        new_user.password,
        may_delete_media=new_user.may_delete_media,
        limits=access.checked_limits(new_user.restricted_tags, new_user.max_rating),
    )
    return _user_details(user, access)


def _user_details(user: UserInfo, access: AccessServiceDependency) -> UserDetails:
    limits = access.limits(user.id)
    return UserDetails(
        id=user.id,
        username=user.username,
        role=user.role,
        max_rating=limits.max_rating,
        restricted_tags=list(limits.restricted_tags),
        restrictions_active=user.role == Role.USER,
        may_delete_media=user.may_delete_media,
        created_at=as_utc(user.created_at),
    )
