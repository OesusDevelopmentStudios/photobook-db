# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""The picture models, which turn a picture into its fingerprint. Only the tagger process uses them: onnxruntime and
NumPy are imported when the first one is loaded, after the network lock."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from PIL import Image

_WHITE = (255, 255, 255)
# The colours the photos model was trained with: their mean and spread, for red, green and blue
_PHOTOS_MEAN = (0.485, 0.456, 0.406)
_PHOTOS_SPREAD = (0.229, 0.224, 0.225)


class PictureModel(Protocol):
    def fingerprint(self, path: Path) -> bytes:
        """Raises OSError or ValueError for a file that is no readable picture."""


@dataclass(frozen=True)
class ModelInfo:
    key: str  # stored with each fingerprint: a new version of a model needs new ones
    file_name: str
    input_side: int  # pixels
    effort: int  # time per picture, compared with the fastest


MODELS = {
    "drawings": ModelInfo("drawings-1", "drawings.onnx", 448, effort=12),
    "photos": ModelInfo("photos-1", "photos.onnx", 224, effort=1),
}


def load_picture_model(folder: Path, name: str, cores: int) -> PictureModel:
    return _OnnxModel(folder / MODELS[name].file_name, _PREPARATIONS[name], cores)


class _OnnxModel:
    def __init__(self, file: Path, prepare: Callable[[Image.Image], Any], cores: int) -> None:
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = cores
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # threads that wait use no CPU
        self._session = onnxruntime.InferenceSession(file, options, providers=["CPUExecutionProvider"])
        self._input_name = self._session.get_inputs()[0].name
        self._prepare = prepare

    def fingerprint(self, path: Path) -> bytes:
        """As 16-bit numbers, scaled to length 1, so that fingerprints compare by a product."""
        import numpy

        with Image.open(path) as picture:
            prepared = self._prepare(_on_white(picture))

        [result] = self._session.run(None, {self._input_name: prepared[None]})
        vector = result[0] if result.ndim == 2 else result[0][0]  # the photos model's first one stands for them all
        return (vector / numpy.linalg.norm(vector)).astype("<f2").tobytes()


def _on_white(picture: Image.Image) -> Image.Image:
    if "A" not in picture.getbands():
        return picture.convert("RGB")

    page = Image.new("RGB", picture.size, _WHITE)
    page.paste(picture, mask=picture.getchannel("A"))
    return page


def _prepared_for_drawings(picture: Image.Image) -> Any:
    """The whole picture on a white square; blue first, from 0 to 255."""
    import numpy

    side = max(picture.size)
    square = Image.new("RGB", (side, side), _WHITE)
    square.paste(picture, ((side - picture.width) // 2, (side - picture.height) // 2))
    target = MODELS["drawings"].input_side
    return numpy.asarray(square.resize((target, target), Image.Resampling.BICUBIC), numpy.float32)[:, :, ::-1]


def _prepared_for_photos(picture: Image.Image) -> Any:
    """The square in the middle; the colours in planes."""
    import numpy

    target = MODELS["photos"].input_side
    scale = target / min(picture.size)
    width, height = (max(target, round(side * scale)) for side in picture.size)
    left, top = (width - target) // 2, (height - target) // 2
    square = picture.resize((width, height), Image.Resampling.BICUBIC).crop((left, top, left + target, top + target))
    colors = numpy.asarray(square, numpy.float32) / 255
    mean, spread = numpy.float32(_PHOTOS_MEAN), numpy.float32(_PHOTOS_SPREAD)
    return ((colors - mean) / spread).transpose(2, 0, 1)


_PREPARATIONS = {"drawings": _prepared_for_drawings, "photos": _prepared_for_photos}
