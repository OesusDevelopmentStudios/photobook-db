# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from photobook_db.admin_web._theme import readable_text_on
from photobook_db.services.media import DELETIONS_KEPT_FOR


def _every_page(request: Request) -> dict[str, Any]:
    """The accent colour, and a newer photobook-db for the notice in the top bar."""
    accent_color = request.app.state.server_settings.web_accent_color()
    return {
        "accent_color": accent_color,
        "accent_text_color": readable_text_on(accent_color),
        "available_update": request.app.state.updates.available_update(),
    }


_environment = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,  # every value inserted is escaped, so user input cannot inject markup
    undefined=StrictUndefined,  # a misspelled or renamed variable fails the page instead of showing nothing
)
_environment.globals["deletions_kept_days"] = DELETIONS_KEPT_FOR.days
templates = Jinja2Templates(env=_environment, context_processors=[_every_page])
