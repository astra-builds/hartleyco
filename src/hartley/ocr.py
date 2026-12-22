"""Local OCR (RapidOCR / ONNX). No network, no cloud."""
from __future__ import annotations

import io
from functools import lru_cache

import numpy as np
from PIL import Image, ImageOps


@lru_cache(maxsize=1)
def _engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def load_image(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    return ImageOps.exif_transpose(img).convert("RGB")


def ocr_segments(img: Image.Image) -> list[tuple[list[list[float]], str, float]]:
    """Return [(box_4pts, text, score)] for each detected text segment."""
    result, _ = _engine()(np.asarray(img))
    return [(r[0], r[1], float(r[2])) for r in (result or [])]


def ocr_text(data: bytes) -> str:
    return "\n".join(t for _, t, _ in ocr_segments(load_image(data)))
