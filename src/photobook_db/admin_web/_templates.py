# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from photobook_db.admin_web._theme import readable_text_on
from photobook_db.services.media import DELETIONS_KEPT_FOR


def _every_page(request: Request) -> dict[str, Any]:
    """The accent colour, a newer photobook-db for the notice in the sidebar, whether that has Tagging, and whether
    it is collapsed: sidebar.js keeps that in a cookie, so that a page comes as it was left."""
    accent_color = request.app.state.server_settings.web_accent_color()
    return {
        "accent_color": accent_color,
        "accent_text_color": readable_text_on(accent_color),
        "available_update": request.app.state.updates.available_update(),
        "has_tagging": request.app.state.auto_tagger is not None,
        "sidebar_collapsed": request.cookies.get("photobook_sidebar") == "collapsed",
    }


def _utc(moment: datetime | None) -> str:
    return "–" if moment is None else f"{moment:%Y-%m-%d %H:%M} UTC"


def _number(value: int) -> str:
    """With a comma every three digits, e.g. 44,727"""
    return f"{value:,}"


def _albums(count: int) -> str:
    return "1 album" if count == 1 else f"{count} albums"


def _photos_and_videos(count: int) -> str:
    return "1 photo or video" if count == 1 else f"{count} photos and videos"


_environment = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,  # every value inserted is escaped, so user input cannot inject markup
    undefined=StrictUndefined,  # a misspelled or renamed variable fails the page instead of showing nothing
)
_environment.globals["deletions_kept_days"] = DELETIONS_KEPT_FOR.days
_environment.filters.update(utc=_utc, albums=_albums, photos_and_videos=_photos_and_videos, number=_number)
templates = Jinja2Templates(env=_environment, context_processors=[_every_page])
