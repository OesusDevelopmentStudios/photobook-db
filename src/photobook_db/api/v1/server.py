# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

import photobook_db
from photobook_db.api.v1.dependencies import (
    AuthServiceDependency,
    CurrentAuthentication,
    VideoProbeDependency,
    SameMachineDependency,
    UpdateCheckDependency,
)
from photobook_db.utils.problems import problem_responses

SERVER_NAME = "photobook-db"
API_VERSION = 1

router = APIRouter(prefix="/server", tags=["server"])


class UpdateNotice(BaseModel):
    version: str = Field(description="The newer release", examples=["0.3.1"])
    same_line: bool = Field(
        description="Of this server's 0.x line (or major version from 1.0): apps that connect now still can after it"
    )
    url: str = Field(description="The release's page")


class ServerInfo(BaseModel):
    name: str
    version: str
    api_version: int
    setup_required: bool
    video_support: bool = Field(description="FFmpeg is installed: the server takes videos")
    update: UpdateNotice | None = Field(
        description="A newer photobook-db release, from the server's daily check; null if none or the check is off"
    )


@router.get("/info", summary="Server name and versions (public)")
def server_info(
    auth: AuthServiceDependency, video_probe: VideoProbeDependency, updates: UpdateCheckDependency
) -> ServerInfo:
    update = updates.available_update()
    notice = None
    if update is not None:
        notice = UpdateNotice(version=update.version, same_line=update.same_line, url=update.url)

    return ServerInfo(
        name=SERVER_NAME,
        version=photobook_db.__version__,
        api_version=API_VERSION,
        setup_required=auth.is_setup_required(),
        video_support=video_probe.available(),
        update=notice,
    )


class LocalLibrary(BaseModel):
    library_dir: str = Field(
        description="The library folder on this computer; a photo's or video's file is there at its storage_path",
        examples=["/home/restricted_user/Pictures/photobook-library"],
    )


@router.get(
    "/local",
    summary="The library folder, for a client on the computer the server runs on",
    responses=problem_responses(401, 404),
)
def local_library(
    machine: Annotated[
        str,
        Query(
            max_length=128,
            description='HMAC-SHA256 of "photobook-db" with the machine ID in /etc/machine-id as the key, in hex',
        ),
    ],
    _user: CurrentAuthentication,
    same_machine: SameMachineDependency,
) -> LocalLibrary:
    """404 not_same_machine when the client is on another computer, or the server knows no machine ID."""
    return LocalLibrary(library_dir=str(same_machine.library_dir_for(machine)))
