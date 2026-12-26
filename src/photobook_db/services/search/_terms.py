# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from collections.abc import Mapping

from photobook_db.db.models import NAMESPACE_NAME_MAX_LENGTH, TAG_NAME_MAX_LENGTH
from photobook_db.services.search._parser import TagMatch
from photobook_db.services.tags import TagName

MAX_TERMS = 50
TERM_MAX_LENGTH = NAMESPACE_NAME_MAX_LENGTH + 2 * TAG_NAME_MAX_LENGTH + 2  # any tag: namespace:name@owner


def tag_matches(match: TagMatch, tag: TagName, copyright_owners: Mapping[str, str] | None = None) -> bool:
    """The same meaning as the database condition built from the match, for a media item not stored yet: an owner also
    owns its copyright tags' tags (hero@sample_studio names hero@sample_game), as copyright_owners say."""
    if tag.namespace != match.namespace:
        return False

    owners = copyright_owners or {}
    if match.owner is not None and match.owner not in (tag.owner, owners.get(tag.owner or "")):
        return False

    return tag.name.startswith(match.name) if match.any_name_starting else tag.name == match.name
