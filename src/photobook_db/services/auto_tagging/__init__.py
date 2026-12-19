# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Tags added by the server itself, learned from the users' tags. The tagger runs only in the auto-tagging edition of
the image; its settings exist in both, so that a switch of the edition keeps them."""

from photobook_db.services.auto_tagging._availability import (
    HardwareCheck,
    Machine,
    StartupCheck,
    Suitability,
    check_hardware,
    this_machine,
)
from photobook_db.services.auto_tagging._fingerprints import FINGERPRINTS_FILE_NAME, Fingerprints, ModelChoice, Picture
from photobook_db.services.auto_tagging._learning_requests import (
    ApplyRequest,
    ApplyResult,
    LearnRequest,
    LearnResult,
    TagItems,
    TagResult,
)
from photobook_db.services.auto_tagging._service import AutoTagging, CategoryState, TooFewExamples
from photobook_db.services.auto_tagging._settings import (
    AUTO_TAG_MODES,
    CATEGORY_NAMESPACE,
    DEFAULT_NEVER,
    DEFAULT_NUMBERS,
    MIN_ACCURACY_LIMITS,
    MIN_EXAMPLES_LIMITS,
    PICTURE_MODELS,
    AutoTaggingSettings,
    CategorySettings,
    ModelNumbers,
)
from photobook_db.services.auto_tagging._tagger_process import (
    IDLE_LIFETIME_SECONDS,
    TaggerFailed,
    TaggerProcess,
    tagger_command,
)

__all__ = [
    "AUTO_TAG_MODES",
    "CATEGORY_NAMESPACE",
    "DEFAULT_NEVER",
    "DEFAULT_NUMBERS",
    "FINGERPRINTS_FILE_NAME",
    "IDLE_LIFETIME_SECONDS",
    "MIN_ACCURACY_LIMITS",
    "MIN_EXAMPLES_LIMITS",
    "PICTURE_MODELS",
    "ApplyRequest",
    "ApplyResult",
    "AutoTagging",
    "AutoTaggingSettings",
    "CategorySettings",
    "CategoryState",
    "Fingerprints",
    "HardwareCheck",
    "LearnRequest",
    "LearnResult",
    "Machine",
    "ModelChoice",
    "ModelNumbers",
    "Picture",
    "StartupCheck",
    "Suitability",
    "TagItems",
    "TagResult",
    "TaggerFailed",
    "TaggerProcess",
    "TooFewExamples",
    "check_hardware",
    "tagger_command",
    "this_machine",
]
