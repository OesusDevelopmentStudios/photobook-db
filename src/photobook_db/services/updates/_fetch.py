# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import http.client
import json
import urllib.request
from dataclasses import dataclass

import photobook_db

RELEASES_URL = "https://api.github.com/repos/OesusDevelopmentStudios/photobook-db/releases/latest"
TIMEOUT_SECONDS = 15
ANSWER_MAX_BYTES = 1024 * 1024  # a release's description is a few kilobytes


class FetchFailed(Exception):
    """The message says why, for the admins."""


@dataclass(frozen=True)
class Release:
    tag: str  # e.g. "v0.3.1"
    url: str  # its page on GitHub


def fetch_latest_release() -> Release:
    """GitHub's latest release, which is never a pre-release or a draft. Sends nothing but the server's version, in the
    User-Agent GitHub asks for. Raises FetchFailed."""
    request = urllib.request.Request(
        RELEASES_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"photobook-db/{photobook_db.__version__}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as answer:
            data = json.loads(answer.read(ANSWER_MAX_BYTES))  # a longer one is cut short: not readable
    except OSError as error:  # also HTTP errors and timeouts
        raise FetchFailed(f"GitHub could not be reached: {error}") from None
    except (http.client.HTTPException, ValueError):  # broken HTTP, or no JSON
        raise FetchFailed("GitHub's answer was not readable.") from None

    tag = data.get("tag_name") if isinstance(data, dict) else None
    url = data.get("html_url") if isinstance(data, dict) else None
    if not isinstance(tag, str) or not isinstance(url, str) or not url.startswith("https://github.com/"):
        raise FetchFailed("GitHub's answer named no release.")

    return Release(tag, url)
