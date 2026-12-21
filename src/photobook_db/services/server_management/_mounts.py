# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Where a folder of the container comes from, as the container's own list of mounts says."""

import re
from pathlib import Path

MOUNTS_FILE = Path("/proc/self/mountinfo")
_ESCAPED = re.compile(r"\\([0-7]{3})")  # a space is \040


def source_of(folder: Path, mounts_file: Path = MOUNTS_FILE) -> str | None:
    """The folder's place on its disk, e.g. /Pictures/library: where the host has the disk mounted, no container can
    tell. None if the folder is no mount, so it is lost with the container."""
    try:
        lines = mounts_file.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None

    source = None
    for line in lines:  # "<id> <parent id> <device> <place on the disk> <folder> …"
        fields = line.split(" ")
        if len(fields) > 4 and _plain(fields[4]) == str(folder):
            source = _plain(fields[3])  # the last one counts: it covers those before

    return source


def _plain(text: str) -> str:
    return _ESCAPED.sub(lambda match: chr(int(match.group(1), 8)), text)
