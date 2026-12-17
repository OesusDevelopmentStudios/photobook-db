# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The two editions of the container image, as the Containerfile describes them."""

import re
from pathlib import Path

CONTAINERFILE = Path(__file__).parents[2] / "Containerfile"


def stages() -> dict[str, str]:
    """Each stage's instructions by its name, in the file's order."""
    parts = re.split(r"^FROM .* AS (\w+)$", CONTAINERFILE.read_text(), flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_a_build_without_a_target_makes_the_standard_edition() -> None:
    assert list(stages())[-1] == "standard"


def test_only_the_auto_tagging_edition_has_the_tagger() -> None:
    of_the_tagger = re.compile(r"\[autotag\]|PHOTOBOOK_AUTO_TAGGING_MODELS|--from=models")
    with_it = [name for name, instructions in stages().items() if of_the_tagger.search(instructions)]

    assert with_it == ["autotag"]
    assert "FROM server AS standard" in CONTAINERFILE.read_text()


def test_onnxruntime_never_runs_with_its_telemetry() -> None:
    for name in ("models", "autotag"):
        assert "ORT_DISABLE_TELEMETRY=1" in stages()[name], name
