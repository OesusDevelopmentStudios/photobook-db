# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"  # only this computer; the container image sets 0.0.0.0
DEFAULT_PORT = 8737
DEFAULT_TRUSTED_PROXIES = ("127.0.0.1",)
DEFAULT_HOST_MACHINE_ID_FILE = Path("/etc/machine-id")
# Settings of earlier versions that do nothing now, with what the server says when one is still set.
RETIRED_VARIABLES = {
    "PHOTOBOOK_IMPORT_DIR": "photobook-db no longer imports from a folder; upload photos and videos with the app",
}


class ConfigError(Exception):
    """An environment variable has a value the server cannot use."""


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    data_dir: Path
    library_dir: Path
    # Proxies whose X-Forwarded-For and X-Forwarded-Proto are believed; "*" trusts every address.
    trusted_proxies: tuple[str, ...] = DEFAULT_TRUSTED_PROXIES
    # In a container, the host's machine ID and folders differ from the container's own.
    host_machine_id_file: Path = DEFAULT_HOST_MACHINE_ID_FILE
    host_library_dir: Path | None = None  # None: library_dir
    host_data_dir: Path | None = None  # only shown to the admin; None: data_dir
    # The folder shared with the host helper for Server Management (/manage in the container); None: no helper
    manage_dir: Path | None = None
    # The picture models of the auto-tagging edition of the image; None: the standard edition, without a tagger
    auto_tagging_models: Path | None = None
    # install.sh --force-auto-tagging: too little memory does not keep the admin from turning it on
    auto_tagging_forced: bool = False
    warnings: tuple[str, ...] = ()  # logged when the server starts


def config_from_environment(environment: Mapping[str, str] = os.environ) -> Config:
    return Config(
        host=environment.get("PHOTOBOOK_HOST", DEFAULT_HOST),
        port=_parse_port(environment.get("PHOTOBOOK_PORT", str(DEFAULT_PORT))),
        data_dir=_data_dir(environment),
        library_dir=_library_dir(environment),
        trusted_proxies=_trusted_proxies(environment.get("PHOTOBOOK_TRUSTED_PROXIES")),
        host_machine_id_file=_absolute_path(environment, "PHOTOBOOK_HOST_MACHINE_ID_FILE")
        or DEFAULT_HOST_MACHINE_ID_FILE,
        host_library_dir=_absolute_path(environment, "PHOTOBOOK_HOST_LIBRARY_DIR"),
        host_data_dir=_absolute_path(environment, "PHOTOBOOK_HOST_DATA_DIR"),
        manage_dir=_absolute_path(environment, "PHOTOBOOK_MANAGE_DIR"),
        auto_tagging_models=_absolute_path(environment, "PHOTOBOOK_AUTO_TAGGING_MODELS"),
        auto_tagging_forced=_switch(environment, "PHOTOBOOK_AUTO_TAGGING_FORCE"),
        warnings=tuple(
            f"{variable} is ignored: {reason}" for variable, reason in RETIRED_VARIABLES.items()
            if variable in environment
        ),
    )


def _switch(environment: Mapping[str, str], variable: str) -> bool:
    """1 is on; unset, empty or 0 is off."""
    text = environment.get(variable, "")
    if text not in ("", "0", "1"):
        raise ConfigError(f"{variable} must be 1 or 0, not {text!r}")

    return text == "1"


def _trusted_proxies(text: str | None) -> tuple[str, ...]:
    """"*", or addresses and networks separated by commas: "127.0.0.1, 10.88.0.0/16"."""
    if text is None:
        return DEFAULT_TRUSTED_PROXIES

    entries = tuple(entry.strip() for entry in text.split(",") if entry.strip())
    if not entries:
        raise ConfigError("PHOTOBOOK_TRUSTED_PROXIES must not be empty; leave it unset for 127.0.0.1")

    for entry in entries:
        if entry != "*":
            try:
                ipaddress.ip_network(entry)
            except ValueError:
                raise ConfigError(f"PHOTOBOOK_TRUSTED_PROXIES: {entry!r} is not an address, a network or *") from None

    return entries


def _parse_port(text: str) -> int:
    if not text.isdigit() or not 1 <= int(text) <= 65535:
        raise ConfigError(f"PHOTOBOOK_PORT must be a number from 1 to 65535, not {text!r}")

    return int(text)


def _data_dir(environment: Mapping[str, str]) -> Path:
    if "PHOTOBOOK_DATA_DIR" in environment:
        return _folder_from(environment, "PHOTOBOOK_DATA_DIR")

    data_home = Path(environment.get("XDG_DATA_HOME") or _home(environment) / ".local" / "share")
    return data_home / "photobook-db"


def _library_dir(environment: Mapping[str, str]) -> Path:
    if "PHOTOBOOK_LIBRARY_DIR" in environment:
        return _folder_from(environment, "PHOTOBOOK_LIBRARY_DIR")

    return _home(environment) / "Pictures" / "photobook-library"


def _absolute_path(environment: Mapping[str, str], variable: str) -> Path | None:
    """Taken as written: a path on the computer a container runs on need not exist inside it."""
    if variable not in environment:
        return None

    path = Path(environment[variable])
    if not path.is_absolute():
        raise ConfigError(f"{variable} must be an absolute path, not {environment[variable]!r}")

    return path


def _folder_from(environment: Mapping[str, str], variable: str) -> Path:
    if not environment[variable]:
        raise ConfigError(f"{variable} must not be empty")

    return Path(environment[variable]).expanduser().resolve()


def _home(environment: Mapping[str, str]) -> Path:
    return Path(environment.get("HOME", str(Path.home())))
