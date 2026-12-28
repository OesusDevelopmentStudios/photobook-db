# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import getpass
import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from photobook_db.app import create_app
from photobook_db.cli import main
from photobook_db.config import Config
from photobook_db.db import DATABASE_FILE_NAME, open_database
from photobook_db.services.auth import AuthService, Role

from .helpers import PASSWORD, raised_problem


@pytest.fixture(autouse=True)
def isolated_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands never touch the user's real folders."""
    monkeypatch.setenv("PHOTOBOOK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PHOTOBOOK_LIBRARY_DIR", str(tmp_path / "library"))


def test_openapi_prints_the_api_schema(config: Config, capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["openapi"])

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == create_app(config).openapi()


def test_serve_refuses_invalid_settings(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PHOTOBOOK_PORT", "not-a-port")

    exit_code = main(["serve"])

    assert exit_code == 1
    assert "PHOTOBOOK_PORT" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("variable", "folder"),
    [
        pytest.param("PHOTOBOOK_DATA_DIR", "data", id="serve_refuses_data_folder_it_cannot_create"),
        pytest.param("PHOTOBOOK_LIBRARY_DIR", "library", id="serve_refuses_library_folder_it_cannot_create"),
    ],
)
def test_serve_refuses_a_folder_it_cannot_create(
    variable: str, folder: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blocking_file = tmp_path / "a-file"
    blocking_file.write_text("not a folder")
    monkeypatch.setenv(variable, str(blocking_file / folder))

    exit_code = main(["serve"])

    assert exit_code == 1
    assert f"cannot create the {folder} folder" in capsys.readouterr().err


def test_serve_trusts_the_configured_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PHOTOBOOK_TRUSTED_PROXIES", "*")
    started: dict[str, object] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **options: started.update(options))

    assert main(["serve"]) == 0

    assert (started["proxy_headers"], started["forwarded_allow_ips"]) == (True, ["*"])


def test_serve_warns_about_a_setting_it_ignores(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PHOTOBOOK_IMPORT_DIR", "/import")
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)

    with caplog.at_level(logging.WARNING):
        assert main(["serve"]) == 0

    assert "PHOTOBOOK_IMPORT_DIR is ignored" in caplog.text


NEW_PASSWORD = "another horse battery"


@pytest.fixture
def auth(tmp_path: Path) -> Iterator[AuthService]:
    """The accounts of a server that keeps running during the command: its database stays open."""
    (tmp_path / "data").mkdir()
    database = open_database(tmp_path / "data" / DATABASE_FILE_NAME)
    yield AuthService(database)
    database.close()


@pytest.fixture
def type_passwords(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    def typed(*passwords: str) -> None:
        answers = iter(passwords)
        monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(answers))

    return typed


def test_reset_gives_the_admin_a_new_password_and_logs_out(
    auth: AuthService, type_passwords: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    auth.create_user("a_user", PASSWORD)
    auth.create_user("sample_admin", PASSWORD, Role.ADMIN)
    old_login = auth.create_token("sample_admin", PASSWORD, "laptop").token
    users_login = auth.create_token("a_user", PASSWORD, "laptop").token
    type_passwords(NEW_PASSWORD, NEW_PASSWORD)

    assert main(["reset-admin-password"]) == 0

    assert "The admin account is sample_admin." in capsys.readouterr().out
    auth.create_token("sample_admin", NEW_PASSWORD, "laptop")
    assert raised_problem(lambda: auth.create_token("sample_admin", PASSWORD, "laptop")).status == 401
    assert raised_problem(lambda: auth.authenticate(old_login)).status == 401
    assert auth.authenticate(users_login).user.username == "a_user"
    auth.create_token("a_user", PASSWORD, "phone")


@pytest.mark.parametrize(
    ("passwords", "message"),
    [
        pytest.param((NEW_PASSWORD, PASSWORD), "the passwords differ", id="typed_differently"),
        pytest.param(("short", "short"), "a password has 8 to 1024 characters", id="too_short"),
    ],
)
def test_reset_changes_nothing_with_a_password_it_refuses(
    auth: AuthService,
    type_passwords: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    passwords: tuple[str, str],
    message: str,
) -> None:
    auth.create_user("sample_admin", PASSWORD, Role.ADMIN)
    login = auth.create_token("sample_admin", PASSWORD, "laptop").token
    type_passwords(*passwords)

    assert main(["reset-admin-password"]) == 1

    assert message in capsys.readouterr().err
    assert auth.authenticate(login).user.username == "sample_admin"


def test_reset_without_a_terminal_changes_nothing(
    auth: AuthService, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_input(_prompt: str) -> str:
        raise EOFError

    auth.create_user("sample_admin", PASSWORD, Role.ADMIN)
    monkeypatch.setattr(getpass, "getpass", no_input)

    assert main(["reset-admin-password"]) == 1

    assert "no password was given" in capsys.readouterr().err
    auth.create_token("sample_admin", PASSWORD, "laptop")


def test_reset_needs_an_admin_account(auth: AuthService, capsys: pytest.CaptureFixture[str]) -> None:
    auth.create_user("a_user", PASSWORD)

    assert main(["reset-admin-password"]) == 1

    assert "/admin/setup" in capsys.readouterr().err


def test_reset_makes_no_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "data").mkdir()

    assert main(["reset-admin-password"]) == 1

    assert "there is no database" in capsys.readouterr().err
    assert list((tmp_path / "data").iterdir()) == []
