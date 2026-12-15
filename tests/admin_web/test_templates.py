# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

import re
from datetime import datetime
from types import SimpleNamespace

import pytest
from jinja2 import UndefinedError

from photobook_db.admin_web._templates import templates


# Otherwise a renamed attribute leaves a column of the namespace page empty without any test noticing.
def test_a_missing_value_fails_the_page_instead_of_showing_nothing() -> None:
    template = templates.env.from_string("<td>{{ match.image_count }}</td>")

    with pytest.raises(UndefinedError):
        template.render(match=SimpleNamespace(media_count=3))


@pytest.mark.parametrize(
    "text, value, shown",
    [
        ("{{ value | utc }}", datetime(2026, 12, 1, 9, 5, 59), "2026-12-01 09:05 UTC"),
        ("{{ value | utc }}", None, "–"),  # e.g. a job that has not finished
        ("{{ value | photos_and_videos }}", 0, "0 photos and videos"),
        ("{{ value | photos_and_videos }}", 1, "1 photo or video"),
        ("{{ value | photos_and_videos }}", 2, "2 photos and videos"),
    ],
)
def test_shows_times_and_counts_alike_on_every_page(text: str, value: object, shown: str) -> None:
    assert templates.env.from_string(text).render(value=value) == shown


# The other tests send forms of their own, with the token of any page.
def test_every_form_sends_the_sessions_csrf_token() -> None:
    sources = {name: templates.env.loader.get_source(templates.env, name)[0] for name in templates.env.list_templates()}
    forms = [
        (name, form)
        for name, source in sources.items()
        for form in re.findall(r'<form method="post".*?</form>', source, re.DOTALL)
        if name not in ("login.html", "setup.html")  # before there is a session
    ]

    assert len(forms) > 20
    assert [name for name, form in forms if 'name="csrf_token" value="{{ session.csrf_token }}"' not in form] == []
