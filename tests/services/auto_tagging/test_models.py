# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""How pictures are prepared, the real models where they are (in the container image), and that onnxruntime, where it is
installed, keeps its telemetry to itself."""

import os
import subprocess
import sys
from pathlib import Path

import numpy
import pytest
from PIL import Image

from photobook_db.services.auto_tagging._models import (
    MODELS,
    _on_white,
    _prepared_for_drawings,
    _prepared_for_photos,
    load_picture_model,
)

RED, BLUE = (255, 0, 0), (0, 0, 255)
# A model that gives back what it gets, made with the onnx package
SMALLEST_MODEL = bytes.fromhex(
    "08083a3d0a130a02696e12036f757422084964656e746974791201675a100a02696e120a0a08080112040a02080162110a036f7574120a0a"
    "08080112040a02080142040a001011"
)


def test_drawings_are_seen_whole_on_white() -> None:
    prepared = _prepared_for_drawings(Image.new("RGB", (200, 100), RED))

    assert (prepared.shape, prepared.dtype) == ((448, 448, 3), numpy.float32)
    assert prepared[224, 224].tolist() == [0, 0, 255]  # blue first
    assert prepared[5, 224].tolist() == [255, 255, 255]  # above the picture


def test_photos_are_seen_in_their_middle() -> None:
    picture = Image.new("RGB", (300, 100), BLUE)
    picture.paste(RED, (100, 0, 200, 100))

    prepared = _prepared_for_photos(picture)

    assert prepared.shape == (3, 224, 224)
    red_plane, _green, blue_plane = prepared[:, 2:-2, 2:-2]  # enlarging it mixes the colours at the edge
    assert red_plane.min() > 2.2 and blue_plane.max() < -1.7  # only the red middle, scaled as in the training


def test_see_through_parts_are_white() -> None:
    assert _on_white(Image.new("RGBA", (10, 10), (*RED, 0))).getpixel((5, 5)) == (255, 255, 255)
    assert _on_white(Image.new("L", (10, 10), 0)).getpixel((5, 5)) == (0, 0, 0)


@pytest.mark.skipif("PHOTOBOOK_AUTO_TAGGING_MODELS" not in os.environ, reason="the image's models are not here")
@pytest.mark.parametrize("name", list(MODELS))
def test_the_images_models_know_a_picture_again(tmp_path: Path, name: str) -> None:
    house = Image.effect_mandelbrot((600, 400), (-2, -1.5, 1, 1.5), 50).convert("RGB")
    house.save(tmp_path / "house.png")
    house.resize((300, 200)).save(tmp_path / "smaller.webp")
    Image.new("RGB", (600, 400), RED).save(tmp_path / "other.png")
    model = load_picture_model(Path(os.environ["PHOTOBOOK_AUTO_TAGGING_MODELS"]), name, cores=1)

    first, smaller, other = (
        numpy.frombuffer(model.fingerprint(tmp_path / file), "<f2").astype(numpy.float32)
        for file in ("house.png", "smaller.webp", "other.png")
    )

    assert numpy.linalg.norm(first) == pytest.approx(1, abs=0.01)
    assert first @ smaller > 0.8
    assert first @ other < first @ smaller - 0.1


# Only where pyproject.toml installs no onnxruntime: anywhere else a missing one fails the test rather than skip it.
@pytest.mark.skipif(sys.version_info >= (3, 15), reason="no onnxruntime for this Python yet")
@pytest.mark.parametrize("switched_off", [True, False])
def test_the_telemetry_switch_works(tmp_path: Path, switched_off: bool) -> None:
    """Without the switch onnxruntime writes a device ID and a queue of reports: then this test still sees what it
    looks for."""
    (tmp_path / "model.onnx").write_bytes(SMALLEST_MODEL)
    code = (
        "from photobook_db.services.auto_tagging._network_lock import refuse_network; refuse_network()\n"
        "import onnxruntime; onnxruntime.InferenceSession('model.onnx', providers=['CPUExecutionProvider'])"
    )
    environment = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    if switched_off:
        environment["ORT_DISABLE_TELEMETRY"] = "1"

    subprocess.run([sys.executable, "-c", code], env=environment, cwd=tmp_path, check=True, capture_output=True)

    written = [path for path in tmp_path.rglob("*") if path.is_file() and path.name != "model.onnx"]
    assert (written == []) is switched_off
