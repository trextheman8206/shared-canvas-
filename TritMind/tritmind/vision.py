"""Image loading shared by the brains, the vision tool and the video learner.

Accepts every way an image can show up: a ``PIL.Image``, a local path, an
``http(s)`` URL, a ``data:`` URI, or raw bytes. Pillow is imported lazily so the
rest of TritMind works without it.
"""
from __future__ import annotations

import base64
import io
import os
import urllib.request
from typing import Any

MAX_SIDE = 1280  # images are shrunk so the longest side is at most this many pixels


def _pil():
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise ImportError("Pillow is needed for images: pip install pillow") from exc
    return Image


def is_image_like(src: Any) -> bool:
    if isinstance(src, (bytes, bytearray)):
        return True
    if isinstance(src, str):
        s = src.strip().lower()
        return s.startswith(("http://", "https://", "data:image/")) or os.path.isfile(src)
    return hasattr(src, "size") and hasattr(src, "convert")  # duck-typed PIL image


def _read_url(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (TritMind image loader)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - user-supplied URL by design
        return resp.read()


def load_image(src: Any, max_side: int | None = MAX_SIDE):
    """Return an RGB ``PIL.Image`` from any supported source, shrunk to ``max_side``."""
    Image = _pil()
    if hasattr(src, "convert") and hasattr(src, "size"):
        img = src
    elif isinstance(src, (bytes, bytearray)):
        img = Image.open(io.BytesIO(src))
    elif isinstance(src, str):
        s = src.strip()
        if s.lower().startswith("data:"):
            _, b64 = s.split(",", 1)
            img = Image.open(io.BytesIO(base64.b64decode(b64)))
        elif s.lower().startswith(("http://", "https://")):
            img = Image.open(io.BytesIO(_read_url(s)))
        elif os.path.isfile(s):
            img = Image.open(s)
        else:
            raise FileNotFoundError(f"image not found: {s}")
    else:
        raise TypeError(f"unsupported image source: {type(src).__name__}")
    img.load()
    img = img.convert("RGB")
    if max_side and max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side))
    return img


def image_to_base64(src: Any, max_side: int | None = MAX_SIDE, fmt: str = "JPEG") -> tuple[str, str]:
    """``(media_type, base64_string)`` - the shape both the Claude and OpenAI-style APIs want."""
    img = load_image(src, max_side)
    buf = io.BytesIO()
    img.save(buf, format=fmt, quality=90) if fmt.upper() == "JPEG" else img.save(buf, format=fmt)
    media = "image/jpeg" if fmt.upper() == "JPEG" else f"image/{fmt.lower()}"
    return media, base64.b64encode(buf.getvalue()).decode("ascii")


def image_to_data_uri(src: Any, max_side: int | None = MAX_SIDE, fmt: str = "JPEG") -> str:
    media, b64 = image_to_base64(src, max_side, fmt)
    return f"data:{media};base64,{b64}"


def save_image(src: Any, path: str, max_side: int | None = None) -> str:
    img = load_image(src, max_side)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    img.save(path)
    return path
