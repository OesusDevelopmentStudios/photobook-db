# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""One setting changed, where the web admin's form saves the numbers and the cores together."""

from photobook_db.services.auto_tagging import PICTURE_MODELS, AutoTaggingSettings, ModelNumbers


def change_numbers(settings: AutoTaggingSettings, model: str, min_examples: int, min_accuracy: int) -> None:
    numbers = {name: settings.numbers(name) for name in PICTURE_MODELS}
    settings.change_numbers_and_cores(numbers | {model: ModelNumbers(min_examples, min_accuracy)}, settings.cores())


def change_cores(settings: AutoTaggingSettings, cores: int) -> None:
    settings.change_numbers_and_cores({name: settings.numbers(name) for name in PICTURE_MODELS}, cores)
