# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import os
import re
import shutil
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from photobook_db.services.server_management._mounts import MOUNTS_FILE, source_of
from photobook_db.services.server_management._status import HelperStatus, read_status
from photobook_db.services.updates import AvailableUpdate
from photobook_db.utils.problems import Problem, validation_error
from photobook_db.utils.time import utc_now

NEEDED_HELPER_VERSION = 1  # the first with port and folder requests
REQUEST_TIMEOUT = timedelta(minutes=10)  # a request the helper has not taken by then counts as failed
# How long the server is away during a move, when the folder is copied to another disk and every file checked: the
# pace of a USB hard disk, and time to stop and start. A rename on the same disk takes seconds instead.
MOVE_BYTES_PER_SECOND = 50_000_000
MOVE_RESTART_TIME = timedelta(seconds=30)
PORT_RANGE = range(1024, 65536)
# Podman's volume syntax, systemd's specifiers and the helper's own rules leave these out of a folder name.
_FORBIDDEN_IN_FOLDERS = re.compile(r"[\s\x00-\x1f\x7f:%\\\"'$`]")
_VOLUME_FOLDER = re.compile(r"/volumes/([^/]+)/_data$")  # where Podman keeps a named volume
_RELEASE_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[.-][0-9A-Za-z.-]+)?")  # as the helper takes them


class RequestKind(StrEnum):
    PORT = "port"
    LIBRARY_DIR = "library_dir"
    DATA_DIR = "data_dir"
    UPDATE = "update"


@dataclass(frozen=True)
class WaitingRequest:
    """A request in the shared folder that the helper has not taken yet."""

    id: str | None
    kind: str
    value: str
    written_at: datetime
    timed_out: bool  # waited longer than REQUEST_TIMEOUT: the helper does not run


@dataclass(frozen=True)
class ManagementState:
    configured: bool  # False: not the container install.sh sets up, so there is no folder shared with a helper
    status: HelperStatus | None  # None: no helper has answered (not installed, or an unreadable status)
    waiting: WaitingRequest | None

    @property
    def available(self) -> bool:
        return self.status is not None and self.status.helper_version >= NEEDED_HELPER_VERSION

    @property
    def busy(self) -> bool:
        working = self.status is not None and self.status.working
        return working or (self.waiting is not None and not self.waiting.timed_out)


@dataclass(frozen=True)
class HostFolder:
    """Where a folder of the server is on the computer it runs on."""

    path: str
    is_volume: bool = False  # the path is a Podman volume's name
    is_partial: bool = False  # its place on its disk: nothing says where the host has the disk mounted
    in_container: bool = False  # a folder of the container alone, lost with it


@dataclass(frozen=True)
class HostFolders:
    library: HostFolder
    data: HostFolder  # the database and the thumbnails


@dataclass(frozen=True)
class DiskSpace:
    free: int  # bytes
    total: int


class ServerManagement:
    """Server Management through the host helper: what it reports in the shared folder, and requests to it (one at a
    time). Values are checked here as far as the server can; the helper checks them again against the host."""

    def __init__(
        self,
        manage_dir: Path | None,
        library_dir: Path,
        data_dir: Path,
        now: Callable[[], datetime] = utc_now,
        host_folders: tuple[Path | None, Path | None] = (None, None),
        mounts_file: Path = MOUNTS_FILE,
    ) -> None:
        """library_dir and data_dir: the folders as the server sees them, to measure what a move takes; host_folders:
        the same two on the host, as far as the environment names them."""
        self._dir = manage_dir
        self._named_folders = host_folders
        self._mounts_file = mounts_file
        self._folders = {RequestKind.LIBRARY_DIR: library_dir, RequestKind.DATA_DIR: data_dir}
        self._now = now
        self._lock = threading.Lock()  # between looking whether the helper is free and writing the request

    def current(self) -> ManagementState:
        if self._dir is None:
            return ManagementState(configured=False, status=None, waiting=None)

        return ManagementState(configured=True, status=read_status(self._dir / "status.json"), waiting=self._waiting())

    def host_folders(self) -> HostFolders:
        """As the helper reports them, so right after a move too; else as the environment names them; else as far as
        the container itself can tell."""
        status = self.current().status
        unit = None if status is None else status.unit
        library, data = self._named_folders
        return HostFolders(
            library=self._host_folder(unit and unit.library_dir, library, self._folders[RequestKind.LIBRARY_DIR]),
            data=self._host_folder(unit and unit.data_dir, data, self._folders[RequestKind.DATA_DIR]),
        )

    def _host_folder(self, reported: str | None, named: Path | None, own: Path) -> HostFolder:
        if reported is not None:
            return HostFolder(reported, is_volume=not reported.startswith("/"))

        if named is not None:
            return HostFolder(str(named))

        if self._dir is None:  # only the container image sets the folder
            return HostFolder(str(own))

        source = source_of(own, self._mounts_file)
        if source is None:
            return HostFolder(str(own), in_container=True)

        volume = _VOLUME_FOLDER.search(source)
        return HostFolder(source, is_partial=True) if volume is None else HostFolder(volume.group(1), is_volume=True)

    def disk_space(self) -> dict[RequestKind, DiskSpace | None]:
        """Of the library folder's disk, and of the database folder's if that is another; None for a folder that
        cannot be read, e.g. on a drive that is not there."""
        library, data = (_disk_space(folder) for folder in self._folders.values())
        spaces = {RequestKind.LIBRARY_DIR: library}
        if library is None or data is None or data.total != library.total:
            spaces[RequestKind.DATA_DIR] = data

        return spaces

    def request_port(self, port: int) -> str:
        """The request's id. Raises 409 server_management_unavailable or server_management_busy, 422
        validation_error."""
        with self._lock:
            state = self._ready()
            if port not in PORT_RANGE:
                raise validation_error("port", f"A port from {PORT_RANGE.start} to {PORT_RANGE.stop - 1}")
            unit = state.status.unit if state.status else None
            if unit is not None and port == unit.port:
                raise validation_error("port", f"The server uses port {port} already")

            return self._write(RequestKind.PORT, str(port))

    def request_folder(self, kind: RequestKind, folder: str) -> str:
        """Moves the library (LIBRARY_DIR) or the database (DATA_DIR) there; the request's id. Raises like
        request_port."""
        with self._lock:
            state = self._ready()
            folder = folder.strip()
            if len(folder) > 1:
                folder = folder.rstrip("/")
            if not folder.startswith("/"):
                raise validation_error("folder", "A full path from /, e.g. /home/you/Pictures/photobook-library")
            if _FORBIDDEN_IN_FOLDERS.search(folder):
                raise validation_error(
                    "folder", "A folder for the server cannot contain spaces, quotes or any of : % \\ $ `"
                )

            unit = state.status.unit if state.status else None
            current = None if unit is None else unit.library_dir if kind == RequestKind.LIBRARY_DIR else unit.data_dir
            if kind == RequestKind.DATA_DIR and current is not None and not current.startswith("/"):
                raise validation_error("folder", f"The database is in the Podman volume {current}; move it by hand")
            if folder == current:
                raise validation_error("folder", "It is there already")

            return self._write(kind, folder)

    def request_update(self, update: AvailableUpdate | None, new_line_confirmed: bool = False) -> str:
        """Updates the server to the release the update check found, never to one a form names; the request's id.
        A new 0.x line needs new_line_confirmed, as the apps of this line cannot connect to it. Raises 409
        no_update_available for None, 422 validation_error, or like request_port."""
        if update is None:
            raise Problem(
                409, "no_update_available", "No newer release", "The update check knows of no newer photobook-db."
            )

        if not update.same_line and not new_line_confirmed:
            raise validation_error("confirmation", "Tick that the apps need their new version too")

        with self._lock:
            self._ready()
            if not _RELEASE_VERSION.fullmatch(update.version):
                raise validation_error("version", "A release such as 0.3.1")

            return self._write(RequestKind.UPDATE, update.version)

    def move_estimate(self, kind: RequestKind) -> timedelta:
        """How long the server will be away while the library (with a database inside it) or the database moves."""
        size = 0
        for folder, _subfolders, files in os.walk(self._folders[kind]):
            for name in files:
                try:
                    size += os.lstat(os.path.join(folder, name)).st_size
                except OSError:  # gone meanwhile
                    pass

        return MOVE_RESTART_TIME + timedelta(seconds=size / MOVE_BYTES_PER_SECOND)

    def _ready(self) -> ManagementState:
        state = self.current()
        if not state.available:
            raise Problem(
                409,
                "server_management_unavailable",
                "No host helper",
                "Server Management needs the host helper, which install.sh adds to the container it sets up.",
            )
        if state.busy:
            raise Problem(
                409,
                "server_management_busy",
                "Server Management is busy",
                "The host helper is still working on the last change.",
            )

        return state

    def _write(self, kind: RequestKind, value: str) -> str:
        """Written beside it and renamed: the helper starts as soon as the request exists, and must read all of it."""
        assert self._dir is not None
        request_id = uuid.uuid4().hex
        written = self._dir / f".request-{request_id}"
        try:
            written.write_text(f"id={request_id}\nkind={kind}\nvalue={value}\n", encoding="utf-8")
            os.replace(written, self._dir / "request")
        finally:
            written.unlink(missing_ok=True)

        return request_id

    def _waiting(self) -> WaitingRequest | None:
        assert self._dir is not None
        path = self._dir / "request"
        try:
            written_at = datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(tzinfo=None)
            fields = dict(
                line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line
            )
        except (OSError, UnicodeDecodeError):  # taken by the helper meanwhile, or not ours
            return None

        return WaitingRequest(
            id=fields.get("id"),
            kind=fields.get("kind", ""),
            value=fields.get("value", ""),
            written_at=written_at,
            timed_out=self._now() - written_at > REQUEST_TIMEOUT,
        )


def _disk_space(folder: Path) -> DiskSpace | None:
    try:
        usage = shutil.disk_usage(folder)
    except OSError:
        return None

    return DiskSpace(usage.free, usage.total)
