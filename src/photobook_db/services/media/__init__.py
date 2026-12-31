# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

from photobook_db.services.media._automatic_tags import (
    AutomaticChange,
    AutomaticChanges,
    CategoryRules,
    TaggingItem,
    matches,
)
from photobook_db.services.media._deletions import (
    DELETIONS_KEPT_DAYS_RANGE,
    DeletedItem,
    DeletionInfo,
    DeletionsService,
)
from photobook_db.services.media._records import MediaRecord, NewMedia
from photobook_db.services.media._rotation import RotationService
from photobook_db.services.media._service import (
    KindSize,
    MediaEvent,
    MediaService,
    duplicate_media,
)
from photobook_db.services.media._variants import VariantsService

__all__ = [
    "AutomaticChange",
    "AutomaticChanges",
    "CategoryRules",
    "DELETIONS_KEPT_DAYS_RANGE",
    "DeletedItem",
    "DeletionInfo",
    "DeletionsService",
    "KindSize",
    "MediaEvent",
    "MediaRecord",
    "MediaService",
    "NewMedia",
    "RotationService",
    "TaggingItem",
    "VariantsService",
    "duplicate_media",
    "matches",
]
