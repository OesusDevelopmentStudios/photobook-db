# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from photobook_db.services.search._parser import TagMatch
from photobook_db.services.tags import TagName

MAX_TERMS = 50
TERM_MAX_LENGTH = 200


def tag_matches(match: TagMatch, tag: TagName) -> bool:
    """The same meaning as the database condition built from the match, for a media item not stored yet."""
    if tag.namespace != match.namespace or (match.owner is not None and tag.owner != match.owner):
        return False

    return tag.name.startswith(match.name) if match.any_name_starting else tag.name == match.name
