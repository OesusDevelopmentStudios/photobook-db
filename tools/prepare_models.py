# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Makes the two picture models of the auto-tagging image, while it is built (see Containerfile):

    python tools/prepare_models.py <folder>

Each turns a picture into numbers that describe it (a fingerprint), from which the server learns the users' tags. They
are downloaded at a fixed revision and checked; the running server downloads nothing."""

import hashlib
import shutil
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

TIMEOUT_SECONDS = 60
CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Download:
    url: str
    sha256: str


# Trained on drawings. Its file is the original, which prepare_drawings_model() cuts and compresses.
DRAWINGS = Download(
    "https://huggingface.co/SmilingWolf/wd-vit-tagger-v3/resolve/7f6b584d0bd3f55c4531f14ba3d4761b2bccdc0f/model.onnx",
    "35f23693620b668f4d53fd3c62bf65e40af739bc52c7eb0fbc49258b58d065b6",
)
# The tensor before the model's last layer, which would turn it into the model's own tag names
DRAWINGS_FINGERPRINT = "/core_model/ReduceMean_output_0"
DRAWINGS_FINGERPRINT_SIZE = 768
# Trained mostly on photos, compressed already
PHOTOS = Download(
    "https://huggingface.co/onnx-community/dinov2-small/resolve/8b1f705a3a7f6f062f6bdd21986c1583d3ef105d/"
    "onnx/model_int8.onnx",
    "dfce54a839b491f395c516350ebb4a78f947e9170a6beac0f2bc5638e0f09d61",
)

NOTICE = f"""\
The picture models in this folder are used under the Apache License 2.0 (LICENSE-Apache-2.0.txt).

drawings.onnx
    WD ViT Tagger v3 by SmilingWolf, https://huggingface.co/SmilingWolf/wd-vit-tagger-v3
    Changed for photobook-db: the last layer (its tag names) removed, the weights compressed to 8 bits.
    Made from {DRAWINGS.url}

photos.onnx
    DINOv2 small by Meta AI, https://huggingface.co/facebook/dinov2-small
    Converted to ONNX and compressed to 8 bits by onnx-community; not changed here.
    From {PHOTOS.url}
"""


class WrongChecksum(Exception):
    """The message names the file and both checksums."""


def download(source: Download, target: Path) -> None:
    """Leaves nothing behind if the file is not the expected one. Raises WrongChecksum or OSError."""
    partial = target.with_name(f"{target.name}.partial")
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(source.url, timeout=TIMEOUT_SECONDS) as answer, partial.open("wb") as file:
            while chunk := answer.read(CHUNK_BYTES):
                digest.update(chunk)
                file.write(chunk)

        if digest.hexdigest() != source.sha256:
            raise WrongChecksum(f"{source.url}: SHA-256 is {digest.hexdigest()}, not {source.sha256}")

        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def prepare_drawings_model(original: Path, target: Path) -> None:
    """Ends the model at its fingerprint and compresses its weights to 8 bits: a quarter of the size and less than half
    of the memory, with fingerprints as good for learning."""
    # Here, so that the tests of the rest need neither package.
    import onnx
    from onnxruntime.quantization import QuantType, quantize_dynamic

    model = onnx.load(original)
    fingerprint = onnx.helper.make_tensor_value_info(
        DRAWINGS_FINGERPRINT, onnx.TensorProto.FLOAT, ["batch", DRAWINGS_FINGERPRINT_SIZE]
    )
    model.graph.value_info.append(fingerprint)  # inside the model it has no declared shape
    with tempfile.TemporaryDirectory() as folder:
        cut = Path(folder) / "cut.onnx"
        extractor = onnx.utils.Extractor(model)
        onnx.save(extractor.extract_model([model.graph.input[0].name], [DRAWINGS_FINGERPRINT]), cut)
        quantize_dynamic(cut, target, weight_type=QuantType.QUInt8, op_types_to_quantize=["MatMul", "Gemm"])


LICENSE_TEXT = Path(__file__).with_name("LICENSE-Apache-2.0.txt")  # beside the script, in the image too


def main(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(LICENSE_TEXT, folder / LICENSE_TEXT.name)
    (folder / "NOTICE.txt").write_text(NOTICE, encoding="utf-8")
    download(PHOTOS, folder / "photos.onnx")
    with tempfile.TemporaryDirectory() as temporary:
        original = Path(temporary) / "drawings.onnx"
        download(DRAWINGS, original)
        prepare_drawings_model(original, folder / "drawings.onnx")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
