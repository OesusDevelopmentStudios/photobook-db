# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import json
import logging
from pathlib import Path

import pytest

from photobook_db.app import create_app
from photobook_db.cli import main
from photobook_db.config import Config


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
