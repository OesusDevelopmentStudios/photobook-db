# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from photobook_db.services.access import AccessService, Restrictions
from photobook_db.services.album_library import AlbumLibrary
from photobook_db.services.albums import AlbumsService
from photobook_db.services.auth import AuthService, Authentication, Role, StreamService, not_authenticated
from photobook_db.services.media import DeletionsService, MediaService, RotationService
from photobook_db.services.importer import ImportFailures, ImporterService, UploadsInProgress
from photobook_db.services.previews import PreviewsService
from photobook_db.services.video_probe import VideoProbe
from photobook_db.services.updates import UpdateCheck
from photobook_db.services.same_machine import SameMachine
from photobook_db.services.search import SearchService
from photobook_db.services.storage import StorageService
from photobook_db.services.tags import TagsService
from photobook_db.services.variants import VariantsService
from photobook_db.utils.integers import Int64
from photobook_db.utils.problems import Problem

# auto_error=False: a missing token is answered with our own 401 problem, not FastAPI's error.
_bearer_token = HTTPBearer(auto_error=False, description="An API token from POST /api/v1/auth/tokens")


def access_service(request: Request) -> AccessService:
    return request.app.state.access


def auth_service(request: Request) -> AuthService:
    return request.app.state.auth


def tags_service(request: Request) -> TagsService:
    return request.app.state.tags


def album_library(request: Request) -> AlbumLibrary:
    return request.app.state.album_library


def albums_service(request: Request) -> AlbumsService:
    return request.app.state.albums


def media_service(request: Request) -> MediaService:
    return request.app.state.media


def deletions_service(request: Request) -> DeletionsService:
    return request.app.state.deletions


def importer_service(request: Request) -> ImporterService:
    return request.app.state.importer


def import_failures(request: Request) -> ImportFailures:
    return request.app.state.import_failures


def uploads_in_progress(request: Request) -> UploadsInProgress:
    return request.app.state.uploads_in_progress


def update_check(request: Request) -> UpdateCheck:
    return request.app.state.updates


def video_probe(request: Request) -> VideoProbe:
    return request.app.state.video_probe


def rotation_service(request: Request) -> RotationService:
    return request.app.state.rotation


def same_machine(request: Request) -> SameMachine:
    return request.app.state.same_machine


def search_service(request: Request) -> SearchService:
    return request.app.state.search


def storage_service(request: Request) -> StorageService:
    return request.app.state.storage


def previews_service(request: Request) -> PreviewsService:
    return request.app.state.previews


def stream_service(request: Request) -> StreamService:
    return request.app.state.streams


def variants_service(request: Request) -> VariantsService:
    return request.app.state.variants


def current_authentication(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_token)],
    auth: Annotated[AuthService, Depends(auth_service)],
) -> Authentication:
    """The request needs `Authorization: Bearer <token>`, or it gets 401."""
    if credentials is None:
        raise not_authenticated()

    return auth.authenticate(credentials.credentials)


def current_restrictions(
    authentication: Annotated[Authentication, Depends(current_authentication)],
    access: Annotated[AccessService, Depends(access_service)],
) -> Restrictions:
    return access.restrictions_for(authentication.user)


def file_restrictions(
    media_id: Int64,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_token)],
    auth: Annotated[AuthService, Depends(auth_service)],
    access: Annotated[AccessService, Depends(access_service)],
    streams: Annotated[StreamService, Depends(stream_service)],
    t: Annotated[Int64 | None, Query(description="With exp and sig: a URL from POST /media/{id}/stream")] = None,
    exp: Annotated[Int64 | None, Query(description="When the stream URL expires, in Unix time")] = None,
    sig: Annotated[str | None, Query(max_length=100, description="The stream URL's signature")] = None,
) -> Restrictions:
    """A player that cannot send the token uses a signed stream URL for that one file instead."""
    if credentials is not None:
        authentication = auth.authenticate(credentials.credentials)
    elif t is not None and exp is not None and sig is not None:
        streams.check(media_id, t, exp, sig)
        authentication = auth.authenticate_token_id(t)
    else:
        raise not_authenticated()

    return access.restrictions_for(authentication.user)


def current_admin(authentication: Annotated[Authentication, Depends(current_authentication)]) -> Authentication:
    """Other users get 403."""
    if authentication.user.role != Role.ADMIN:
        raise Problem(403, "forbidden", "Admins only", "This needs an admin account.")

    return authentication


AlbumLibraryDependency = Annotated[AlbumLibrary, Depends(album_library)]
AlbumsServiceDependency = Annotated[AlbumsService, Depends(albums_service)]
AccessServiceDependency = Annotated[AccessService, Depends(access_service)]
AuthServiceDependency = Annotated[AuthService, Depends(auth_service)]
TagsServiceDependency = Annotated[TagsService, Depends(tags_service)]
MediaServiceDependency = Annotated[MediaService, Depends(media_service)]
DeletionsServiceDependency = Annotated[DeletionsService, Depends(deletions_service)]
ImporterServiceDependency = Annotated[ImporterService, Depends(importer_service)]
ImportFailuresDependency = Annotated[ImportFailures, Depends(import_failures)]
UploadsInProgressDependency = Annotated[UploadsInProgress, Depends(uploads_in_progress)]
PreviewsServiceDependency = Annotated[PreviewsService, Depends(previews_service)]
RotationServiceDependency = Annotated[RotationService, Depends(rotation_service)]
VideoProbeDependency = Annotated[VideoProbe, Depends(video_probe)]
UpdateCheckDependency = Annotated[UpdateCheck, Depends(update_check)]
SameMachineDependency = Annotated[SameMachine, Depends(same_machine)]
SearchServiceDependency = Annotated[SearchService, Depends(search_service)]
StorageServiceDependency = Annotated[StorageService, Depends(storage_service)]
StreamServiceDependency = Annotated[StreamService, Depends(stream_service)]
VariantsServiceDependency = Annotated[VariantsService, Depends(variants_service)]
CurrentAuthentication = Annotated[Authentication, Depends(current_authentication)]
CurrentAdmin = Annotated[Authentication, Depends(current_admin)]
CurrentRestrictions = Annotated[Restrictions, Depends(current_restrictions)]
FileRestrictions = Annotated[Restrictions, Depends(file_restrictions)]
