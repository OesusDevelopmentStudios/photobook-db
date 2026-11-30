# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from types import SimpleNamespace

import pytest
from jinja2 import UndefinedError

from photobook_db.admin_web._templates import templates


# Otherwise a renamed attribute leaves a column of the namespace page empty without any test noticing.
def test_a_missing_value_fails_the_page_instead_of_showing_nothing() -> None:
    template = templates.env.from_string("<td>{{ match.image_count }}</td>")

    with pytest.raises(UndefinedError):
        template.render(match=SimpleNamespace(media_count=3))
