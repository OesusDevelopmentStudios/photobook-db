# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re
import threading
import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, NoResultFound

from photobook_db.db import Database
from photobook_db.db.models import ApiToken, Tag, User, UserRestriction
from photobook_db.services.auth import AuthService, Role, UserLimits, _service
from photobook_db.services.auth._login_attempts import ATTEMPT_WINDOW, MAX_FAILED_ATTEMPTS, LoginAttempts

from ...helpers import PASSWORD, DiskFull, raised_problem


class TestClock:
    """Time that only moves when a test moves it."""

    __test__ = False  # not a test class for pytest

    def __init__(self) -> None:
        self.current = datetime(2026, 11, 12, 12, 0, 0)

    def now(self) -> datetime:
        return self.current

    def advance(self, duration: timedelta) -> None:
        self.current += duration


@pytest.fixture
def clock() -> TestClock:
    return TestClock()


@pytest.fixture
def auth(database: Database, clock: TestClock) -> AuthService:
    return AuthService(database, now=clock.now)


def restricted_tags(database: Database, user_id: int) -> list[str]:
    with database.session() as session:
        tags = select(UserRestriction.term).where(UserRestriction.user_id == user_id)
        return list(session.scalars(tags.order_by(UserRestriction.term)))


def max_rating(database: Database, user_id: int) -> str | None:
    with database.session() as session:
        return session.scalar(select(Tag.name).join(User, User.max_rating_id == Tag.id).where(User.id == user_id))


def test_setup_is_required_until_an_admin_exists(auth: AuthService) -> None:
    assert auth.is_setup_required()

    auth.create_user("restricted_user", PASSWORD, Role.USER)
    assert auth.is_setup_required()

    auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    assert not auth.is_setup_required()
    assert auth.setup_code() is None


def test_setup_code_is_readable_and_stays_the_same(auth: AuthService) -> None:
    code = auth.setup_code()

    assert code is not None
    assert re.fullmatch(r"[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}-[2-9A-HJKMNP-Z]{4}", code)
    assert auth.setup_code() == code


def test_complete_setup_creates_the_first_admin(auth: AuthService) -> None:
    code = auth.setup_code()
    assert code is not None

    admin = auth.complete_setup(code.lower().replace("-", " "), "Admin_User", PASSWORD)  # typed casually

    assert admin.username == "admin_user"
    assert admin.role == Role.ADMIN
    assert not auth.is_setup_required()


def test_complete_setup_refuses_wrong_code(auth: AuthService) -> None:
    problem = raised_problem(lambda: auth.complete_setup("AAAA-BBBB-CCCC", "admin_user", PASSWORD))

    assert (problem.status, problem.code) == (403, "wrong_setup_code")
    assert auth.is_setup_required()


def test_complete_setup_only_once(auth: AuthService) -> None:
    code = auth.setup_code()
    assert code is not None
    auth.complete_setup(code, "admin_user", PASSWORD)

    problem = raised_problem(lambda: auth.complete_setup(code, "intruder", PASSWORD))

    assert (problem.status, problem.code) == (409, "setup_done")


def test_usernames_are_lowercase_and_unique(auth: AuthService) -> None:
    user = auth.create_user("  Restricted_User ", PASSWORD, Role.USER)

    problem = raised_problem(lambda: auth.create_user("RESTRICTED_USER", PASSWORD, Role.USER))

    assert user.username == "restricted_user"
    assert (problem.status, problem.code) == (409, "already_exists")


@pytest.mark.parametrize("username", ["", "with space", "slash/name", "x" * 33, "émile"])
def test_refuses_invalid_username(auth: AuthService, username: str) -> None:
    problem = raised_problem(lambda: auth.create_user(username, PASSWORD, Role.USER))

    assert (problem.status, problem.code) == (422, "validation_error")
    assert problem.extra["errors"][0]["field"] == "username"


def test_refuses_short_password(auth: AuthService) -> None:
    problem = raised_problem(lambda: auth.create_user("restricted_user", "short", Role.USER))

    assert problem.extra["errors"][0]["field"] == "password"


def test_stores_only_an_argon2id_hash_of_the_password(auth: AuthService, database: Database) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)

    with database.session() as session:
        password_hash = session.scalars(select(User.password_hash)).one()

    assert password_hash.startswith("$argon2id$")
    assert PASSWORD not in password_hash


def test_login_returns_token_that_authenticates(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)

    new_token = auth.create_token("Restricted_User", PASSWORD, "laptop (photobook 0.1.0)")
    authentication = auth.authenticate(new_token.token)

    assert re.fullmatch(r"pk_[A-Za-z0-9_-]{43}", new_token.token)
    assert new_token.user.username == "restricted_user"
    assert authentication.user == new_token.user
    assert authentication.token_id == new_token.info.id


def test_stores_only_the_tokens_sha256(auth: AuthService, database: Database) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    new_token = auth.create_token("restricted_user", PASSWORD, "laptop")

    with database.session() as session:
        stored = session.scalars(select(ApiToken)).one()

    assert len(stored.token_sha256) == 64
    assert new_token.token not in stored.token_sha256


@pytest.mark.parametrize(("username", "password"), [("restricted_user", "wrong password"), ("nobody", PASSWORD)])
def test_wrong_username_or_password_get_the_same_answer(auth: AuthService, username: str, password: str) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)

    problem = raised_problem(lambda: auth.create_token(username, password, "laptop"))

    assert (problem.status, problem.code) == (401, "not_authenticated")
    assert problem.detail == "Wrong username or password, or the token is unknown or revoked."


def test_unknown_token_is_not_authenticated(auth: AuthService) -> None:
    problem = raised_problem(lambda: auth.authenticate("pk_unknown"))

    assert (problem.status, problem.code) == (401, "not_authenticated")


def test_using_a_token_updates_last_used(auth: AuthService, clock: TestClock) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    new_token = auth.create_token("restricted_user", PASSWORD, "laptop")

    clock.advance(timedelta(hours=2))
    auth.authenticate(new_token.token)

    assert auth.list_tokens(new_token.user.id)[0].last_used_at == clock.now()


# Each thumbnail is a request: within a minute the time is not written again
def test_last_used_is_written_at_most_once_a_minute(auth: AuthService, clock: TestClock) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    new_token = auth.create_token("restricted_user", PASSWORD, "laptop")
    first_use = clock.now()

    clock.advance(timedelta(seconds=59))
    auth.authenticate(new_token.token)
    assert auth.list_tokens(new_token.user.id)[0].last_used_at == first_use

    clock.advance(timedelta(seconds=1))
    auth.authenticate(new_token.token)
    assert auth.list_tokens(new_token.user.id)[0].last_used_at == clock.now()


def test_lists_only_own_tokens(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    laptop = auth.create_token("restricted_user", PASSWORD, "laptop")
    auth.create_token("restricted_user", PASSWORD, "phone")
    auth.create_token("admin_user", PASSWORD, "desktop")

    devices = [token.device_name for token in auth.list_tokens(laptop.user.id)]

    assert devices == ["laptop", "phone"]


def test_revoked_token_no_longer_authenticates(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    new_token = auth.create_token("restricted_user", PASSWORD, "laptop")

    auth.revoke_token(new_token.user.id, new_token.info.id)

    assert raised_problem(lambda: auth.authenticate(new_token.token)).status == 401


def test_a_login_is_found_by_its_id_while_it_lasts(auth: AuthService, clock: TestClock) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    device = auth.create_token("restricted_user", PASSWORD, "laptop")
    web_login = auth.create_token("restricted_user", PASSWORD, "Web admin", lifetime=timedelta(hours=1))

    assert auth.authenticate_token_id(device.info.id).user == device.user
    auth.revoke_token(device.user.id, device.info.id)
    clock.advance(timedelta(hours=1))

    assert raised_problem(lambda: auth.authenticate_token_id(device.info.id)).status == 401  # revoked
    assert raised_problem(lambda: auth.authenticate_token_id(web_login.info.id)).status == 401  # expired
    assert raised_problem(lambda: auth.authenticate_token_id(9999)).status == 401  # never existed


def test_cannot_revoke_another_users_token(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    admin = auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    restricted_users_token = auth.create_token("restricted_user", PASSWORD, "laptop")

    problem = raised_problem(lambda: auth.revoke_token(admin.id, restricted_users_token.info.id))

    assert (problem.status, problem.code) == (404, "not_found")
    auth.authenticate(restricted_users_token.token)


def test_token_with_a_lifetime_expires(auth: AuthService, clock: TestClock) -> None:
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    web_login = auth.create_token("admin_user", PASSWORD, "Web admin", lifetime=timedelta(hours=12))
    device = auth.create_token("admin_user", PASSWORD, "laptop")

    clock.advance(timedelta(hours=11, minutes=59))
    auth.authenticate(web_login.token)
    clock.advance(timedelta(minutes=1))

    assert raised_problem(lambda: auth.authenticate(web_login.token)).status == 401
    auth.authenticate(device.token)  # device tokens do not expire
    assert web_login.info.expires_at == datetime(2026, 11, 13, 0, 0) and device.info.expires_at is None


def test_expired_tokens_are_removed_at_the_next_login(auth: AuthService, clock: TestClock) -> None:
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    auth.create_token("admin_user", PASSWORD, "Web admin", lifetime=timedelta(hours=12))
    clock.advance(timedelta(hours=13))

    new_login = auth.create_token("admin_user", PASSWORD, "Web admin", lifetime=timedelta(hours=12))

    assert [token.id for token in auth.list_tokens(new_login.user.id)] == [new_login.info.id]


def test_admins_only_login_refuses_other_users(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)

    problem = raised_problem(lambda: auth.create_token("restricted_user", PASSWORD, "Web admin", admins_only=True))

    assert (problem.status, problem.code) == (403, "forbidden")
    assert auth.list_tokens(auth.list_users()[0].id) == []


def fail_logins(auth: AuthService, count: int) -> None:
    for _ in range(count):
        raised_problem(lambda: auth.create_token("restricted_user", "wrong password", "laptop"))


def test_blocks_logins_after_ten_failures(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    fail_logins(auth, 10)

    problem = raised_problem(
        lambda: auth.create_token("restricted_user", PASSWORD, "laptop")
    )  # even the right password

    assert (problem.status, problem.code) == (429, "too_many_attempts")
    assert problem.headers == {"Retry-After": "900"}


def test_allows_logins_again_after_fifteen_minutes(auth: AuthService, clock: TestClock) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    fail_logins(auth, 10)

    clock.advance(timedelta(minutes=15))

    auth.create_token("restricted_user", PASSWORD, "laptop")


def test_successful_login_resets_the_failure_count(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    fail_logins(auth, 9)
    auth.create_token("restricted_user", PASSWORD, "laptop")

    fail_logins(auth, 9)

    auth.create_token("restricted_user", PASSWORD, "laptop")  # 18 failures in all, but never 10 in a row


def test_tries_at_the_same_moment_cannot_pass_the_limit_together(
    auth: AuthService, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    checked: list[str] = []

    def slow_and_wrong(_password_hash: str | None, password: str) -> bool:
        checked.append(password)
        time.sleep(0.2)
        return False

    monkeypatch.setattr(_service, "verify_password", slow_and_wrong)
    guesses = [
        threading.Thread(target=lambda: raised_problem(lambda: auth.create_token("restricted_user", "guess", "laptop")))
        for _ in range(20)
    ]
    for guess in guesses:
        guess.start()

    for guess in guesses:
        guess.join()

    assert len(checked) == MAX_FAILED_ATTEMPTS


def test_names_tried_long_ago_are_forgotten() -> None:
    attempts = LoginAttempts()
    start = datetime(2026, 1, 1)
    for number in range(1000):
        attempts.start(f"guess_{number}", start)

    for number in range(600):  # enough for a sweep: the names doubled since the last one
        attempts.start(f"later_{number}", start + ATTEMPT_WINDOW)

    assert len(attempts._tries) <= 600


def test_lists_users_by_name(auth: AuthService) -> None:
    auth.create_user("restricted_user", PASSWORD, Role.USER)
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)

    assert [user.username for user in auth.list_users()] == ["admin_user", "restricted_user"]


def test_new_password_replaces_the_old_and_logs_out_everywhere(auth: AuthService) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)
    old_token = auth.create_token("restricted_user", PASSWORD, "laptop")

    auth.update_user(restricted_user.id, password="a brand new password")

    assert raised_problem(lambda: auth.authenticate(old_token.token)).status == 401
    assert raised_problem(lambda: auth.create_token("restricted_user", PASSWORD, "laptop")).status == 401
    auth.create_token("restricted_user", "a brand new password", "laptop")


def test_new_users_are_standard_users(auth: AuthService) -> None:
    assert auth.create_user("restricted_user", PASSWORD).role == Role.USER


def test_there_is_only_one_admin_account(auth: AuthService, database: Database) -> None:
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)

    problem = raised_problem(lambda: auth.create_user("second", PASSWORD, Role.ADMIN))

    assert (problem.status, problem.code) == (409, "admin_exists")
    with database.session() as session:  # the database refuses a second one too
        session.add(User(username="second", password_hash="x", role="admin", created_at=datetime(2026, 11, 15)))
        with pytest.raises(IntegrityError):
            session.commit()


def test_renaming_keeps_the_logins(auth: AuthService) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)
    token = auth.create_token("restricted_user", PASSWORD, "laptop")

    renamed = auth.update_user(restricted_user.id, username=" Username ")

    assert renamed.username == "username"
    assert auth.authenticate(token.token).user == renamed
    auth.create_token("username", PASSWORD, "laptop")


@pytest.mark.parametrize("username, code", [("admin_user", "already_exists"), ("with space", "validation_error")])
def test_renaming_refuses_taken_or_invalid_names(auth: AuthService, username: str, code: str) -> None:
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)

    assert raised_problem(lambda: auth.update_user(restricted_user.id, username=username)).code == code
    assert auth.get_user(restricted_user.id).username == "restricted_user"


def test_a_taken_name_with_a_new_password_changes_nothing(auth: AuthService) -> None:
    auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)
    token = auth.create_token("restricted_user", PASSWORD, "laptop")

    problem = raised_problem(lambda: auth.update_user(restricted_user.id, username="admin_user", password="new one!"))

    assert problem.code == "already_exists"
    assert auth.authenticate(token.token).user.username == "restricted_user"


def test_keeps_the_limits_with_the_account(auth: AuthService, database: Database) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD, limits=UserLimits(("general:draft",), "public"))
    assert restricted_tags(database, restricted_user.id) == ["general:draft"]
    assert max_rating(database, restricted_user.id) == "public"

    auth.update_user(restricted_user.id, limits=UserLimits(("character:*", "general:secret"), "private"))
    auth.update_user(restricted_user.id, username="username")

    assert restricted_tags(database, restricted_user.id) == ["character:*", "general:secret"]
    assert max_rating(database, restricted_user.id) == "private"

    auth.update_user(restricted_user.id, limits=UserLimits())

    assert restricted_tags(database, restricted_user.id) == [] and max_rating(database, restricted_user.id) is None


def test_a_rating_deleted_meanwhile_does_not_lift_the_limit(auth: AuthService) -> None:
    with pytest.raises(NoResultFound):
        auth.create_user("restricted_user", PASSWORD, limits=UserLimits((), "gone"))

    assert auth.list_users() == []


@pytest.mark.usefixtures("failing_restriction_writes")
def test_no_account_without_its_restricted_tags(auth: AuthService) -> None:
    with pytest.raises(DiskFull):
        auth.create_user("restricted_user", PASSWORD, limits=UserLimits(("general:draft",)))

    assert auth.list_users() == []


@pytest.mark.usefixtures("failing_restriction_writes")
def test_no_change_without_the_new_restricted_tags(auth: AuthService) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD)

    with pytest.raises(DiskFull):
        auth.update_user(restricted_user.id, username="username", limits=UserLimits(("general:draft",)))

    assert auth.get_user(restricted_user.id).username == "restricted_user"


def test_deleting_a_user_removes_their_tokens(auth: AuthService) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)
    token = auth.create_token("restricted_user", PASSWORD, "laptop")

    auth.delete_user(restricted_user.id)

    assert auth.list_users() == []
    assert raised_problem(lambda: auth.authenticate(token.token)).status == 401


def test_the_admin_account_cannot_be_deleted(auth: AuthService) -> None:
    admin = auth.create_user("admin_user", PASSWORD, Role.ADMIN)

    problem = raised_problem(lambda: auth.delete_user(admin.id))

    assert (problem.status, problem.code) == (409, "admin_not_deletable")
    assert auth.list_users() == [admin]


def test_finds_a_user_by_id(auth: AuthService) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)

    assert auth.get_user(restricted_user.id) == restricted_user


@pytest.mark.parametrize("action", ["get", "update", "delete"])
def test_unknown_user_is_not_found(auth: AuthService, action: str) -> None:
    def use_unknown_user() -> None:
        if action == "get":
            auth.get_user(999)
        elif action == "update":
            auth.update_user(999, username="restricted_user")
        else:
            auth.delete_user(999)

    problem = raised_problem(use_unknown_user)

    assert (problem.status, problem.code) == (404, "not_found")


def test_new_password_must_be_long_enough(auth: AuthService) -> None:
    restricted_user = auth.create_user("restricted_user", PASSWORD, Role.USER)

    assert raised_problem(lambda: auth.update_user(restricted_user.id, password="short")).code == "validation_error"


def test_confirms_a_password_asked_again(auth: AuthService) -> None:
    admin = auth.create_user("admin_user", PASSWORD, Role.ADMIN)

    auth.confirm_password(admin.id, PASSWORD)

    problem = raised_problem(lambda: auth.confirm_password(admin.id, "not the password"))
    assert (problem.status, problem.code) == (403, "wrong_password")


def test_a_password_asked_again_counts_towards_the_login_limit(auth: AuthService) -> None:
    admin = auth.create_user("admin_user", PASSWORD, Role.ADMIN)
    for _ in range(10):
        raised_problem(lambda: auth.confirm_password(admin.id, "not the password"))

    assert raised_problem(lambda: auth.confirm_password(admin.id, PASSWORD)).code == "too_many_attempts"
    assert raised_problem(lambda: auth.create_token("admin_user", PASSWORD, "laptop")).code == "too_many_attempts"
