# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""photobook-db's versions: MAJOR.MINOR.PATCH, a release tag with a leading "v", a build of the code between releases
with a suffix (0.3.0.dev0), which comes before the release itself."""

import re

_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(.*)")

type Version = tuple[int, int, int, int]  # the last: 0 before the release (a suffix), 1 the release


def parse_version(text: str) -> Version | None:
    """None if it is no version."""
    match = _VERSION.fullmatch(text.strip())
    if match is None:
        return None

    major, minor, patch, suffix = match.groups()
    return int(major), int(minor), int(patch), 0 if suffix else 1


def same_line(first: Version, second: Version) -> bool:
    """Before 1.0, a 0.x line is all the versions of one x (0.3.0, 0.3.1); from 1.0 on, one major version."""
    if first[0] == 0 or second[0] == 0:
        return first[:2] == second[:2]

    return first[0] == second[0]
