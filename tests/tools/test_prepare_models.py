# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The download of the picture models. What is made of them is checked in the built image."""

import hashlib
import importlib.util
import io
import urllib.request
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).parents[2] / "tools" / "prepare_models.py"
MODEL = b"a picture model"
APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"  # of apache.org's text


@pytest.fixture
def script() -> ModuleType:
    """tools/ is no package, so its script is loaded by its path."""
    spec = importlib.util.spec_from_file_location("prepare_models", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def server_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_arguments, **_options: io.BytesIO(MODEL))


def test_keeps_the_expected_file(script: ModuleType, tmp_path: Path) -> None:
    expected = script.Download("https://example.org/model.onnx", hashlib.sha256(MODEL).hexdigest())

    script.download(expected, tmp_path / "model.onnx")

    assert [path.name for path in tmp_path.iterdir()] == ["model.onnx"]
    assert (tmp_path / "model.onnx").read_bytes() == MODEL


def test_refuses_another_file_and_leaves_nothing(script: ModuleType, tmp_path: Path) -> None:
    other = script.Download("https://example.org/model.onnx", hashlib.sha256(b"another model").hexdigest())

    with pytest.raises(script.WrongChecksum, match="https://example.org/model.onnx"):
        script.download(other, tmp_path / "model.onnx")

    assert list(tmp_path.iterdir()) == []


def test_the_folder_has_the_licence_and_notice_of_the_models(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "download", lambda _source, target: target.write_bytes(MODEL))
    monkeypatch.setattr(script, "prepare_drawings_model", lambda _original, target: target.write_bytes(MODEL))

    script.main(tmp_path / "models")

    folder = tmp_path / "models"
    assert sorted(path.name for path in folder.iterdir()) == [
        "LICENSE-Apache-2.0.txt",
        "NOTICE.txt",
        "drawings.onnx",
        "photos.onnx",
    ]
    licence = (folder / "LICENSE-Apache-2.0.txt").read_bytes()
    assert hashlib.sha256(licence).hexdigest() == APACHE_2_0_SHA256
    assert "LICENSE-Apache-2.0.txt" in (folder / "NOTICE.txt").read_text(encoding="utf-8")
