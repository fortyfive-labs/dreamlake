"""The parts of a 3D scene: measured points, cameras and objects. Metres, Z up, one shared frame."""

from __future__ import annotations

import json
import math
import struct
from typing import Any, Literal, Sequence

import numpy as np

from .images import Blob, model

Change = Literal["same", "moved", "added", "removed"]


def points_glb(xyz: Any, rgb: Any = None) -> bytes:
    """A GLB with one point cloud. `rgb` is whole numbers 0..255 or fractions 0..1. The axes are kept as they are."""
    xyz = np.ascontiguousarray(xyz, "<f4").reshape(-1, 3)
    if not len(xyz) or not np.isfinite(xyz).all():
        raise ValueError("a point cloud needs at least one point, and every coordinate must be finite")
    colors = np.full((len(xyz), 4), 255, np.uint8)
    if rgb is None:
        colors[:, :3] = 150
    else:
        rgb = np.asarray(rgb).reshape(-1, 3)
        if len(rgb) != len(xyz):
            raise ValueError(f"{len(xyz)} points but {len(rgb)} colours")
        if np.issubdtype(rgb.dtype, np.integer):
            colors[:, :3] = np.clip(rgb, 0, 255)
        elif rgb.max() > 1.001:
            raise ValueError("colours must be whole numbers 0..255 or fractions 0..1")
        else:
            colors[:, :3] = (np.clip(rgb, 0, 1) * 255).round()
    body = xyz.tobytes() + colors.tobytes()
    info = {
        "asset": {"version": "2.0", "generator": "dreamlake-workflow"}, "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"mode": 0, "attributes": {"POSITION": 0, "COLOR_0": 1}}]}],
        "buffers": [{"byteLength": len(body)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": xyz.nbytes},
                        {"buffer": 0, "byteOffset": xyz.nbytes, "byteLength": colors.nbytes}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": len(xyz), "type": "VEC3",
                       "min": xyz.min(0).tolist(), "max": xyz.max(0).tolist()},
                      {"bufferView": 1, "componentType": 5121, "normalized": True, "count": len(xyz), "type": "VEC4"}],
    }
    head = json.dumps(info, separators=(",", ":")).encode()
    head += b" " * (-len(head) % 4)
    return (struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(head) + 8 + len(body)) + struct.pack("<I4s", len(head), b"JSON") + head
            + struct.pack("<I4s", len(body), b"BIN\0") + body)


def layer(name: str, source: Any, *, colors: Any = None, visit: str | None = None) -> dict[str, Any]:
    """Points (an N x 3 array, with `colors`) or the bytes of a GLB. At most 4 MB: about 250,000 points."""
    blob = source if isinstance(source, Blob) else model(source if isinstance(source, bytes) else points_glb(source, colors))
    return _drop({"name": name, "src": blob, "visit": visit})


def camera(position: Sequence[float], rotation: Any, fov: float, *, image: Any = None, name: str | None = None,
           visit: str | None = None) -> dict[str, Any]:
    """Where a photo was taken. `rotation` is the 3 x 3 camera-to-world matrix (columns: right, down, forward)
    or a quaternion x y z w. `fov` is vertical, in degrees. `image` is the photo."""
    r = np.asarray(rotation, float)
    return _drop({"position": _floats(position, 3), "rotation": _quaternion(r) if r.shape == (3, 3) else _floats(r, 4),
                  "fov": float(fov), "image": image, "name": name, "visit": visit})


def item(name: str, center: Sequence[float], size: Sequence[float], *, yaw: float = 0.0, visit: str | None = None,
         change: Change | None = None, moved_from: Sequence[float] | None = None, seen: Sequence[int] | None = None,
         error: float | None = None) -> dict[str, Any]:
    """An object as an upright box. `seen` are the indexes of the cameras that see it, `error` is in metres."""
    return _drop({"name": name, "center": _floats(center, 3), "size": _floats(size, 3), "yaw": float(yaw), "visit": visit,
                  "change": change, "from": None if moved_from is None else _floats(moved_from, 3),
                  "seen": None if seen is None else [int(i) for i in seen], "error": None if error is None else float(error)})


def _drop(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


def _floats(values: Any, count: int) -> list[float]:
    out = [round(float(v), 6) for v in np.asarray(values, float).reshape(-1)]
    if len(out) != count or not all(map(math.isfinite, out)):
        raise ValueError(f"expected {count} finite numbers, got {out}")
    return out


def _quaternion(r: np.ndarray) -> list[float]:
    if not np.allclose(r @ r.T, np.eye(3), atol=1e-3) or np.linalg.det(r) < 0:
        raise ValueError("the rotation of a camera must be a rotation matrix")
    # The eigenvector of the largest eigenvalue, which is stable for every angle.
    (a, b, c), (d, e, f), (g, h, i) = r
    k = np.array([[a - e - i, b + d, c + g, h - f], [b + d, e - a - i, f + h, c - g],
                  [c + g, f + h, i - a - e, d - b], [h - f, c - g, d - b, a + e + i]]) / 3
    q = np.linalg.eigh(k)[1][:, -1]
    return _floats(q if q[3] >= 0 else -q, 4)
