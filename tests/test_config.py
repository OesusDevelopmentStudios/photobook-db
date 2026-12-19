# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from pathlib import Path

import pytest

from photobook_db.config import DEFAULT_HOST, DEFAULT_PORT, Config, ConfigError, config_from_environment

HOME = {"HOME": "/home/user"}


def test_uses_defaults_without_environment_variables() -> None:
    assert config_from_environment(HOME) == Config(
        host=DEFAULT_HOST,
        port=DEFAULT_PORT,
        data_dir=Path("/home/user/.local/share/photobook-db"),
        library_dir=Path("/home/user/Pictures/photobook-library"),
    )


def test_reads_environment_variables() -> None:
    environment = HOME | {
        "PHOTOBOOK_HOST": "0.0.0.0",
        "PHOTOBOOK_PORT": "9000",
        "PHOTOBOOK_DATA_DIR": "/data",
        "PHOTOBOOK_LIBRARY_DIR": "/library",
    }

    assert config_from_environment(environment) == Config(
        host="0.0.0.0", port=9000, data_dir=Path("/data"), library_dir=Path("/library")
    )


def test_an_import_folder_is_ignored_with_a_warning() -> None:
    config = config_from_environment(HOME | {"PHOTOBOOK_IMPORT_DIR": "/import"})

    assert config.warnings == (
        "PHOTOBOOK_IMPORT_DIR is ignored: photobook-db no longer imports from a folder; "
        "upload photos and videos with the app",
    )


@pytest.mark.parametrize("variable", ["PHOTOBOOK_DATA_DIR", "PHOTOBOOK_LIBRARY_DIR"])
def test_relative_folders_become_absolute_without_dot_dot(
    variable: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "server").mkdir()
    monkeypatch.chdir(tmp_path / "server")

    config = config_from_environment(HOME | {variable: "../test/./library"})

    folder = {"PHOTOBOOK_DATA_DIR": config.data_dir, "PHOTOBOOK_LIBRARY_DIR": config.library_dir}[variable]
    assert folder == tmp_path.resolve() / "test" / "library"


def test_data_folder_follows_xdg_data_home() -> None:
    environment = HOME | {"XDG_DATA_HOME": "/home/user/data"}

    assert config_from_environment(environment).data_dir == Path("/home/user/data/photobook-db")


@pytest.mark.parametrize(
    "text, trusted",
    [(None, ("127.0.0.1",)), ("*", ("*",)), (" 127.0.0.1, 10.88.0.0/16 ,::1", ("127.0.0.1", "10.88.0.0/16", "::1"))],
    ids=["unset", "any", "addresses and networks"],
)
def test_reads_the_trusted_proxies(text: str | None, trusted: tuple[str, ...]) -> None:
    environment = HOME if text is None else HOME | {"PHOTOBOOK_TRUSTED_PROXIES": text}

    assert config_from_environment(environment).trusted_proxies == trusted


def test_reads_where_the_host_keeps_its_machine_id_and_the_folders() -> None:
    environment = HOME | {
        "PHOTOBOOK_LIBRARY_DIR": "/library",
        "PHOTOBOOK_HOST_MACHINE_ID_FILE": "/run/host/machine-id",
        "PHOTOBOOK_HOST_LIBRARY_DIR": "/home/user/Pictures/photobook-library",
        "PHOTOBOOK_HOST_DATA_DIR": "/home/user/Pictures/photobook-library/.photobook",
    }

    config = config_from_environment(environment)

    assert config.host_machine_id_file == Path("/run/host/machine-id")
    assert config.host_library_dir == Path(
        "/home/user/Pictures/photobook-library"
    )  # need not exist in a container
    assert config.host_data_dir == Path("/home/user/Pictures/photobook-library/.photobook")


def test_uses_this_computers_machine_id_and_folders_by_default() -> None:
    config = config_from_environment(HOME)

    assert config.host_machine_id_file == Path("/etc/machine-id")
    assert (config.host_library_dir, config.host_data_dir) == (None, None)


def test_reads_the_folder_shared_with_the_host_helper() -> None:
    assert config_from_environment(HOME | {"PHOTOBOOK_MANAGE_DIR": "/manage"}).manage_dir == Path("/manage")
    assert config_from_environment(HOME).manage_dir is None  # not in a container install.sh sets up


@pytest.mark.parametrize(
    ("variable", "text"),
    [
        *(pytest.param(variable, "", id=f"rejects_empty_folders-{variable}")
          for variable in ["PHOTOBOOK_DATA_DIR", "PHOTOBOOK_LIBRARY_DIR"]),
        *(pytest.param("PHOTOBOOK_PORT", text, id=f"rejects_invalid_port-{text}")
          for text in ["", "http", "-1", "0", "65536", "80.5"]),
        *(pytest.param("PHOTOBOOK_TRUSTED_PROXIES", text, id=f"rejects_invalid_trusted_proxies-{text}")
          for text in ["", " , ", "localhost", "10.0.0.0/33"]),
        *(pytest.param(variable, "Pictures/photobook-library", id=f"host_paths_must_be_absolute-{variable}")
          for variable in ["PHOTOBOOK_HOST_MACHINE_ID_FILE", "PHOTOBOOK_HOST_LIBRARY_DIR", "PHOTOBOOK_HOST_DATA_DIR",
                           "PHOTOBOOK_MANAGE_DIR"]),
        *(pytest.param("PHOTOBOOK_AUTO_TAGGING_FORCE", text, id=f"force_is_1_or_0-{text}") for text in ["yes", "2"]),
    ],
)
def test_rejects_invalid_values(variable: str, text: str) -> None:
    with pytest.raises(ConfigError, match=variable):
        config_from_environment(HOME | {variable: text})


def test_the_auto_tagging_edition_names_its_models() -> None:
    models = config_from_environment(HOME | {"PHOTOBOOK_AUTO_TAGGING_MODELS": "/opt/photobook-models"})

    assert models.auto_tagging_models == Path("/opt/photobook-models")
    assert config_from_environment(HOME).auto_tagging_models is None  # the standard edition


@pytest.mark.parametrize(("text", "forced"), [(None, False), ("", False), ("0", False), ("1", True)])
def test_auto_tagging_is_forced_only_when_asked(text: str | None, forced: bool) -> None:
    environment = HOME if text is None else HOME | {"PHOTOBOOK_AUTO_TAGGING_FORCE": text}

    assert config_from_environment(environment).auto_tagging_forced == forced
