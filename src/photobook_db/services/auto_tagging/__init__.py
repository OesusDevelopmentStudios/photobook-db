# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Tags added by the server itself, learned from the users' tags. The tagger runs only in the auto-tagging edition of
the image; its settings exist in both, so that a switch of the edition keeps them.

Each name is imported when it is first used: the tagger process runs modules of this package that need none of the
server's, and would otherwise load all of them, 0.7 s and over 100 MB, before its network lock."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

# For editors and type checkers, which do not follow __getattr__ (nor does flake8, hence noqa); a test keeps these
# and _NAMES the same.
if TYPE_CHECKING:
    from photobook_db.services.auto_tagging._availability import (  # noqa: F401
        HardwareCheck,
        StartupCheck,
        Suitability,
        this_machine,
    )
    from photobook_db.services.auto_tagging._fingerprints import FINGERPRINTS_FILE_NAME, Fingerprints  # noqa: F401
    from photobook_db.services.auto_tagging._service import AutoTagging, CategoryState  # noqa: F401
    from photobook_db.services.auto_tagging._settings import (  # noqa: F401
        AUTO_TAG_MODES,
        DEFAULT_NEVER,
        DEFAULT_NUMBERS,
        MIN_ACCURACY_LIMITS,
        MIN_EXAMPLES_LIMITS,
        PICTURE_MODELS,
        AutoTaggingSettings,
        CategorySettings,
        ModelNumbers,
    )
    from photobook_db.services.auto_tagging._tagger_process import TaggerProcess, tagger_command  # noqa: F401

# By module of this package: what the server uses of it
_NAMES = {
    "_availability": ["HardwareCheck", "StartupCheck", "Suitability", "this_machine"],
    "_fingerprints": ["FINGERPRINTS_FILE_NAME", "Fingerprints"],
    "_service": ["AutoTagging", "CategoryState"],
    "_settings": [
        "AUTO_TAG_MODES",
        "DEFAULT_NEVER",
        "DEFAULT_NUMBERS",
        "MIN_ACCURACY_LIMITS",
        "MIN_EXAMPLES_LIMITS",
        "PICTURE_MODELS",
        "AutoTaggingSettings",
        "CategorySettings",
        "ModelNumbers",
    ],
    "_tagger_process": ["TaggerProcess", "tagger_command"],
}
_MODULE_OF = {name: module for module, names in _NAMES.items() for name in names}

__all__ = sorted(_MODULE_OF)


def __getattr__(name: str) -> Any:
    module = _MODULE_OF.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    value = getattr(import_module(f"{__name__}.{module}"), name)
    globals()[name] = value  # found at once from now on
    return value
