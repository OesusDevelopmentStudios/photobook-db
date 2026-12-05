# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""status.json as the host helper writes it, read defensively: a file that does not parse counts as no helper."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_MAX_STATUS_BYTES = 1024 * 1024  # the helper writes a few kilobytes


@dataclass(frozen=True)
class UnitValues:
    """What the server's Quadlet unit on the host says now."""

    port: int | None  # on the host
    address: str  # the host address the port is published on; "" for every address (other devices too)
    image: str | None
    library_dir: str | None  # host paths
    data_dir: str | None  # a host path, or the name of a Podman volume


@dataclass(frozen=True)
class HelperRequest:
    id: str | None
    kind: str
    value: str


@dataclass(frozen=True)
class Progress:
    done: int  # copying: bytes; checking: files read in both folders
    total: int


@dataclass(frozen=True)
class HelperStatus:
    helper_version: int
    working: bool
    unit: UnitValues | None  # None: the helper found no unit
    request: HelperRequest | None  # the one it works on, or the last one
    phase: str | None  # while moving a folder: stopping, moving, copying, checking or starting
    progress: Progress | None
    outcome: str | None  # done, refused (nothing changed) or failed (the old settings are back)
    message: str | None
    finished_at: datetime | None  # UTC, naive as everywhere in the server
    log: tuple[str, ...]  # the last lines of the helper's log


def read_status(path: Path) -> HelperStatus | None:
    try:
        with path.open(encoding="utf-8") as file:
            data = json.loads(file.read(_MAX_STATUS_BYTES))
        return _status_from(data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _status_from(data: dict[str, Any]) -> HelperStatus:
    version = data["helper_version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("no helper version")

    unit = data.get("unit")
    request = data.get("request")
    progress = data.get("progress")
    finished_at = _text(data.get("finished_at"))
    return HelperStatus(
        helper_version=version,
        working=data.get("state") == "working",
        unit=None if unit is None else UnitValues(
            port=_number(unit.get("port")),
            address=_text(unit.get("address")) or "",
            image=_text(unit.get("image")),
            library_dir=_text(unit.get("library_dir")),
            data_dir=_text(unit.get("data_dir")),
        ),
        request=None if request is None else HelperRequest(
            id=_text(request.get("id")), kind=str(request["kind"]), value=str(request.get("value", ""))
        ),
        phase=_text(data.get("phase")),
        progress=None if progress is None else Progress(done=_number(progress["done"]) or 0,
                                                        total=_number(progress["total"]) or 0),
        outcome=_text(data.get("outcome")),
        message=_text(data.get("message")),
        finished_at=None if finished_at is None else _utc(datetime.fromisoformat(finished_at)),
        log=tuple(str(line) for line in data.get("log") or ()),
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment
