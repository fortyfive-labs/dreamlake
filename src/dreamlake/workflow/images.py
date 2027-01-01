"""Turn whatever the caller has (path, bytes, PIL, numpy) into one stored image."""

from __future__ import annotations

import hashlib
import io
import os
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image, ImageOps

MAX_SIDE = 1280
MAX_VIDEO = 32 * 2**20


@dataclass(frozen=True)
class Blob:
    data: bytes
    mime: str
    width: int
    height: int

    @property
    def ref(self) -> str:
        return "blob:" + hashlib.sha256(self.data).hexdigest()

    def image(self, caption: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {"src": self.ref, "width": self.width, "height": self.height}
        if caption:
            out["caption"] = caption
        return out


def model(data: bytes) -> Blob:
    """A GLB file: points or meshes for a space."""
    if data[:4] != b"glTF":
        raise ValueError("a layer must be a GLB file")
    return Blob(bytes(data), "model/gltf-binary", 0, 0)


def video(source: Any) -> tuple[Blob, float]:
    """An MP4 file (path or bytes) and its length in seconds. At most 32 MB."""
    data = bytes(source) if isinstance(source, (bytes, bytearray)) else open(source, "rb").read()
    if data[4:8] != b"ftyp":
        raise ValueError("a video must be an MP4 file")
    if len(data) > MAX_VIDEO:
        raise ValueError(f"a video has at most {MAX_VIDEO // 2**20} MB, this one has {len(data) / 2**20:.0f} MB")
    width, height, seconds = _mp4_header(data)
    return Blob(data, "video/mp4", width, height), seconds


def _boxes(data: bytes, start: int, end: int):
    while start + 8 <= end:
        size, kind, head = int.from_bytes(data[start:start + 4], "big"), data[start + 4:start + 8], 8
        if size == 1:
            size, head = int.from_bytes(data[start + 8:start + 16], "big"), 16
        size = size or end - start
        if size < head:
            return
        yield kind, start + head, min(start + size, end)
        start += size


def _mp4_header(data: bytes) -> tuple[int, int, float]:
    """Width, height and seconds, from the boxes `mvhd` and `tkhd`."""
    width = height = 0
    seconds = 0.0
    for kind, a, b in _boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for inner, c, d in _boxes(data, a, b):
            if inner == b"mvhd":
                long = data[c] == 1
                at = c + (20 if long else 12)
                scale = int.from_bytes(data[at:at + 4], "big")
                seconds = int.from_bytes(data[at + 4:at + (12 if long else 8)], "big") / max(scale, 1)
            elif inner == b"trak":
                for deep, e, f in _boxes(data, c, d):
                    if deep == b"tkhd":
                        w, h = (int.from_bytes(data[f - n:f - n + 4], "big") >> 16 for n in (8, 4))
                        turned = int.from_bytes(data[f - 44:f - 40], "big", signed=True) == 0   # the matrix turns it by 90 degrees
                        if w * h > width * height:
                            width, height = (h, w) if turned else (w, h)
    if not width or not height:
        raise ValueError("this MP4 file has no picture track")
    return width, height, seconds


def to_pil(source: Any) -> Image.Image:
    if isinstance(source, Image.Image):
        return source
    if isinstance(source, (str, os.PathLike)):
        with Image.open(source) as im:
            im.load()
            return ImageOps.exif_transpose(im)
    if isinstance(source, (bytes, bytearray)):
        with Image.open(io.BytesIO(source)) as im:
            im.load()
            return ImageOps.exif_transpose(im)
    array = np.asarray(source)
    if array.dtype == bool:
        array = array.astype(np.uint8) * 255
    elif np.issubdtype(array.dtype, np.floating):
        array = (np.clip(np.nan_to_num(array), 0, 1) * 255).round().astype(np.uint8)
    elif array.dtype != np.uint8:
        raise TypeError(f"image array must be uint8, float in 0..1, or bool, not {array.dtype}")
    if array.ndim == 3 and array.shape[2] == 1:
        array = array[..., 0]
    return Image.fromarray(array)


def encode(source: Any) -> Blob:
    im = to_pil(source)
    if max(im.size) > MAX_SIDE:
        im = im.copy()  # thumbnail works in place, and the picture can belong to the caller
        im.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    if im.mode in ("RGBA", "LA", "P"):
        im.convert("RGBA").save(out, "PNG", optimize=True)
        mime = "image/png"
    else:
        im.convert("RGB").save(out, "JPEG", quality=88)
        mime = "image/jpeg"
    return Blob(out.getvalue(), mime, *im.size)
