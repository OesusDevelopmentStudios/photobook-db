# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from photobook_db.db import Database
from photobook_db.db.models import Album, ApiToken, Tag, User, UserRestriction, album_restriction
from photobook_db.services.auth._login_attempts import LoginAttempts
from photobook_db.services.auth._passwords import hash_password, needs_rehash, verify_password
from photobook_db.services.auth._setup_code import generate_setup_code, setup_codes_match
from photobook_db.services.auth._tokens import generate_token, token_sha256
from photobook_db.services.auth._validation import check_password, check_username, normalized_username
from photobook_db.services.tags import ALBUM_NAMESPACE
from photobook_db.utils.problems import Problem, validation_error
from photobook_db.utils.time import utc_now

# Shown to the minute; every thumbnail is a request, and writing each would compete with real changes
_LAST_USED_PRECISION = timedelta(minutes=1)
_ALBUM = f"{ALBUM_NAMESPACE}:"


class Role(StrEnum):
    ADMIN = "admin"
    USER = "user"


@dataclass(frozen=True)
class UserInfo:
    id: int
    username: str
    role: Role
    created_at: datetime
    may_delete_media: bool = False


@dataclass(frozen=True)
class UserLimits:
    """What a user may not see or give, as AccessService.checked_limits() gives it."""

    restricted_tags: tuple[str, ...] = ()  # album:trip is that album, not a word: stored by its id
    max_rating: str | None = None  # a rating's name; None: every rating


@dataclass(frozen=True)
class TokenInfo:
    id: int
    device_name: str
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime | None


@dataclass(frozen=True)
class NewToken:
    token: str  # only here; the server keeps just its SHA-256
    info: TokenInfo
    user: UserInfo


@dataclass(frozen=True)
class Authentication:
    user: UserInfo
    token_id: int


class AuthService:
    def __init__(self, database: Database, now: Callable[[], datetime] = utc_now) -> None:
        self._database = database
        self._now = now
        self._login_attempts = LoginAttempts()
        self._setup_code: str | None = None

    def is_setup_required(self) -> bool:
        with self._database.session() as session:
            return self._admin_count(session) == 0

    def setup_code(self) -> str | None:
        """None once an admin exists. Lives only in memory: a restart prints a new one."""
        if not self.is_setup_required():
            return None

        if self._setup_code is None:
            self._setup_code = generate_setup_code()

        return self._setup_code

    def complete_setup(self, entered_code: str, username: str, password: str) -> UserInfo:
        expected_code = self.setup_code()
        if expected_code is None:
            raise Problem(409, "setup_done", "Setup is already done", "An admin account exists already.")

        if not setup_codes_match(expected_code, entered_code):
            raise Problem(403, "wrong_setup_code", "Wrong setup code", "The code is in the server log.")

        user = self.create_user(username, password, Role.ADMIN)
        self._setup_code = None
        return user

    def create_user(
        self,
        username: str,
        password: str,
        role: Role = Role.USER,
        may_delete_media: bool = False,
        limits: UserLimits = UserLimits(),
    ) -> UserInfo:
        """The limits are saved together with the account, so that it never sees more."""
        username = normalized_username(username)
        check_username(username)
        check_password(password)
        user = User(
            username=username,
            password_hash=hash_password(password),
            role=role,
            created_at=self._now(),
            may_delete_media=may_delete_media,
        )
        with self._database.session() as session:
            if role == Role.ADMIN and self._admin_count(session) > 0:
                raise Problem(409, "admin_exists", "There is an admin account already",
                              "A server has one admin account; new accounts are standard users.")

            session.add(user)
            try:
                session.flush()  # gives the user an id
            except IntegrityError:
                raise _username_taken(username) from None

            _replace_limits(session, user, limits)
            session.commit()
            return _user_info(user)

    def list_users(self) -> list[UserInfo]:
        with self._database.session() as session:
            return [_user_info(user) for user in session.scalars(select(User).order_by(User.username))]

    def get_user(self, user_id: int) -> UserInfo:
        """Raises 404 not_found."""
        with self._database.session() as session:
            return _user_info(_existing_user(session, user_id))

    def update_user(
        self,
        user_id: int,
        username: str | None = None,
        password: str | None = None,
        may_delete_media: bool | None = None,
        limits: UserLimits | None = None,
    ) -> UserInfo:
        """None keeps a value."""
        if username is not None:
            username = normalized_username(username)
            check_username(username)

        if password is not None:
            check_password(password)

        with self._database.session() as session:
            user = _existing_user(session, user_id)
            if username is not None:
                user.username = username
                try:
                    session.flush()  # here, as any later query flushes it too
                except IntegrityError:
                    raise _username_taken(username) from None

            if password is not None:
                user.password_hash = hash_password(password)
                session.execute(delete(ApiToken).where(ApiToken.user_id == user_id))

            if may_delete_media is not None:
                user.may_delete_media = may_delete_media

            if limits is not None:
                _replace_limits(session, user, limits)

            session.commit()
            return _user_info(user)

    def delete_user(self, user_id: int) -> None:
        """Their tokens go with them. Raises 404, or 409 admin_not_deletable for the admin account."""
        with self._database.session() as session:
            user = _existing_user(session, user_id)
            if user.role == Role.ADMIN:
                raise Problem(409, "admin_not_deletable", "The admin account cannot be deleted",
                              "It can be renamed and given a new password instead.")

            session.delete(user)
            session.commit()

    def create_token(
        self,
        username: str,
        password: str,
        device_name: str,
        lifetime: timedelta | None = None,
        admins_only: bool = False,
    ) -> NewToken:
        """Wrong username and wrong password give the same answer. With admins_only, other users get 403 forbidden."""
        username = normalized_username(username)
        now = self._now()
        retry_after = self._login_attempts.start(username, now)
        if retry_after is not None:
            raise Problem(
                429,
                "too_many_attempts",
                "Too many failed logins",
                "Wait before trying again.",
                headers={"Retry-After": str(retry_after)},
            )

        with self._database.session() as session:
            user = session.scalars(select(User).where(User.username == username)).one_or_none()
            if not verify_password(user.password_hash if user else None, password):
                raise not_authenticated()

            self._login_attempts.succeeded(username)
            if admins_only and user.role != Role.ADMIN:
                raise Problem(403, "forbidden", "Admins only", "This needs an admin account.")

            if needs_rehash(user.password_hash):
                user.password_hash = hash_password(password)

            token = generate_token()
            api_token = ApiToken(
                user_id=user.id,
                token_sha256=token_sha256(token),
                device_name=device_name,
                created_at=now,
                last_used_at=now,
                expires_at=None if lifetime is None else now + lifetime,
            )
            session.execute(delete(ApiToken).where(ApiToken.expires_at <= now))
            session.add(api_token)
            session.commit()
            return NewToken(token=token, info=_token_info(api_token), user=_user_info(user))

    def confirm_password(self, user_id: int, password: str) -> None:
        """Asked again before a change that matters, such as the web admin's Server Management. Failures count
        towards the login limit. Raises 403 wrong_password or 429 too_many_attempts."""
        with self._database.session() as session:
            self._check_current_password(_existing_user(session, user_id), password)

    def _check_current_password(self, user: User, password: str) -> None:
        now = self._now()
        retry_after = self._login_attempts.start(user.username, now)
        if retry_after is not None:
            raise Problem(
                429,
                "too_many_attempts",
                "Too many failed attempts",
                "Wait before trying again.",
                headers={"Retry-After": str(retry_after)},
            )

        # 403, not 401: the login itself is fine, and a client must not log out over a typo.
        if not verify_password(user.password_hash, password):
            raise Problem(403, "wrong_password", "Wrong password", "The current password is not right.")

        self._login_attempts.succeeded(user.username)

    def authenticate(self, token: str) -> Authentication:
        """Raises 401 for an unknown, revoked or expired token."""
        with self._database.session() as session:
            api_token = session.scalars(
                select(ApiToken).where(ApiToken.token_sha256 == token_sha256(token))
            ).one_or_none()
            return self._authenticated(session, api_token)

    def authenticate_token_id(self, token_id: int) -> Authentication:
        """Raises 401 once that login is revoked or expired."""
        with self._database.session() as session:
            return self._authenticated(session, session.get(ApiToken, token_id))

    def _authenticated(self, session: Session, api_token: ApiToken | None) -> Authentication:
        now = self._now()
        if api_token is None or (api_token.expires_at is not None and api_token.expires_at <= now):
            raise not_authenticated()

        user = session.get_one(User, api_token.user_id)
        if now - api_token.last_used_at >= _LAST_USED_PRECISION:
            api_token.last_used_at = now
            session.commit()

        return Authentication(user=_user_info(user), token_id=api_token.id)

    def list_tokens(self, user_id: int) -> list[TokenInfo]:
        with self._database.session() as session:
            api_tokens = session.scalars(
                select(ApiToken).where(ApiToken.user_id == user_id).order_by(ApiToken.created_at, ApiToken.id)
            )
            return [_token_info(api_token) for api_token in api_tokens]

    def revoke_token(self, user_id: int, token_id: int) -> None:
        """Only the user's own tokens; another user's token behaves as if it did not exist."""
        with self._database.session() as session:
            result = session.execute(delete(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == user_id))
            session.commit()

        if result.rowcount == 0:
            raise Problem(404, "not_found", "Token not found")

    @staticmethod
    def _admin_count(session: Session) -> int:
        return session.scalar(select(func.count()).select_from(User).where(User.role == Role.ADMIN)) or 0


def not_authenticated() -> Problem:
    return Problem(
        401,
        "not_authenticated",
        "Not authenticated",
        "Wrong username or password, or the token is unknown or revoked.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _username_taken(username: str) -> Problem:
    return Problem(409, "already_exists", "Username is taken", f"A user {username!r} exists already.")


def _existing_user(session: Session, user_id: int) -> User:
    user = session.get(User, user_id)
    if user is None:
        raise Problem(404, "not_found", "User not found")

    return user


def _replace_limits(session: Session, user: User, limits: UserLimits) -> None:
    session.execute(delete(UserRestriction).where(UserRestriction.user_id == user.id))
    session.execute(delete(album_restriction).where(album_restriction.c.user_id == user.id))
    albums = {tag.removeprefix(_ALBUM) for tag in limits.restricted_tags if tag.startswith(_ALBUM)}
    session.add_all(
        UserRestriction(user_id=user.id, term=tag) for tag in limits.restricted_tags if not tag.startswith(_ALBUM)
    )
    if albums:
        album_ids = session.scalars(select(Album.id).where(Album.tag.in_(albums))).all()
        if len(album_ids) != len(albums):  # one was renamed since the check: not to lift its restriction
            raise validation_error("body.restricted_tags", "An album was renamed or deleted meanwhile. Try again.")

        session.execute(insert(album_restriction), [{"user_id": user.id, "album_id": one} for one in album_ids])

    user.max_rating_id = None
    if limits.max_rating is not None:
        # Only ratings have a level. One deleted meanwhile fails here, rather than lifting the limit
        rating = select(Tag.id).where(Tag.level.is_not(None), Tag.name == limits.max_rating)
        user.max_rating_id = session.scalars(rating).one()


def _user_info(user: User) -> UserInfo:
    return UserInfo(
        id=user.id,
        username=user.username,
        role=Role(user.role),
        created_at=user.created_at,
        may_delete_media=user.may_delete_media,
    )


def _token_info(api_token: ApiToken) -> TokenInfo:
    return TokenInfo(
        id=api_token.id,
        device_name=api_token.device_name,
        created_at=api_token.created_at,
        last_used_at=api_token.last_used_at,
        expires_at=api_token.expires_at,
    )
