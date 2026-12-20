"""Recover an axial direction guide from a registered comparison sample.

Only directional evidence is read from EmbroiderAnything; its colours, routes,
trim commands and geometry are not passed to the sewing engine.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import cv2
import numpy as np


DEFAULT_ARCHIVE = Path(__file__).resolve().parent / "comparison" / "patterns.zip"
GUIDE_FILES = ("sample.json", "mask.png", "pattern.npz")


@contextmanager
def resolve_guide(image_path, explicit=None, archive=DEFAULT_ARCHIVE):
    """Resolve a local override, sidecar, or exact image match in the bundled archive."""
    if explicit is not None:
        yield Path(explicit), "explicit"
        return
    image_path = Path(image_path)
    sidecar = image_path.with_name(image_path.name + ".ea-guide")
    if sidecar.is_dir():
        yield sidecar, "sidecar"
        return
    if Path(archive).is_file():
        digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
        with ZipFile(archive) as bundle:
            for name in sorted(bundle.namelist()):
                if name.count("/") != 1 or not name.endswith("/sample.json"):
                    continue
                meta = bundle.read(name)
                if json.loads(meta)["source"]["image_sha256"] != digest:
                    continue
                prefix = name.rsplit("/", 1)[0]
                with TemporaryDirectory(prefix="threaddigit-guide-") as work:
                    directory = Path(work)
                    (directory / "sample.json").write_bytes(meta)
                    for filename in GUIDE_FILES[1:]:
                        (directory / filename).write_bytes(bundle.read(f"{prefix}/{filename}"))
                    yield directory, "archive"
                return
    yield None, None


def routing_regressions(native, guided):
    """The default guide must not buy texture at the cost of more machine work."""
    return [key for key in ("trims", "color_changes", "jumps_over_auto_trim", "too_long")
            if guided[key] > native[key]]


def _verify(file, expected):
    if hashlib.sha256(file.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Guide registration failed: {file.name} does not match sample.json")


def crop_grid(mask, margin, grid):
    """Map the documented upstream mask crop and normalized grid to photo pixels."""
    ys, xs = np.nonzero(mask)
    if not len(xs):
        raise ValueError("Guide mask is empty")
    pad = round(margin * max(int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1))
    x0, x1 = max(0, int(xs.min()) - pad), min(mask.shape[1], int(xs.max()) + 1 + pad)
    y0, y1 = max(0, int(ys.min()) - pad), min(mask.shape[0], int(ys.max()) + 1 + pad)
    h, w = y1 - y0, x1 - x0
    if w < 2 or h < 2 or grid < 2:
        raise ValueError("Guide crop or grid is too small")
    cells = grid - 1
    ax = 1.0 if w >= h else max(1, round(cells * w / h)) / cells
    ay = 1.0 if h >= w else max(1, round(cells * h / w)) / cells
    return (x0, y0, x1, y1), (ax, ay)


def load_moments(directory, image_path, shape, mm_per_pixel):
    """Rasterize supported fill tangents as double-angle moments in full photo coordinates."""
    directory = Path(directory)
    meta = json.loads((directory / "sample.json").read_text())
    archive, mask_path = directory / "pattern.npz", directory / "mask.png"
    _verify(Path(image_path), meta["source"]["image_sha256"])
    _verify(archive, meta["sha256"]["pattern.npz"])
    _verify(mask_path, meta["sha256"]["mask.png"])
    mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
    if mask is None or mask.shape != shape:
        raise ValueError("Guide mask dimensions differ from the original photo")
    mask = mask > 127
    cfg = meta["config_paper"]
    margin, grid = float(cfg["margin"]), int(cfg["grid"])
    if not np.isfinite(margin) or not 0 <= margin <= 1 or not 2 <= grid <= 8192:
        raise ValueError("Invalid guide crop configuration")
    (x0, y0, x1, y1), (ax, ay) = crop_grid(mask, margin, grid)
    factor = np.array([(x1 - x0 - 1) / ax, -(y1 - y0 - 1) / ay])
    offset = np.array([x0, y1 - 1])
    moments = np.zeros((3, *shape), np.float32)
    with np.load(archive, allow_pickle=False) as data:
        width_mm = float(data["scale_mm"].item())
        if not np.isfinite(width_mm) or width_mm <= 0 or not np.isclose(width_mm, float(cfg["mm"])):
            raise ValueError("Guide scale does not agree with sample.json")
        layers = data["stroke_layers"]
        if layers.ndim != 1 or not np.issubdtype(layers.dtype, np.integer):
            raise ValueError("Invalid stroke layers")
        for i, layer in enumerate(layers):
            if layer not in (0, 1):
                continue  # no ridge/line-only stitches: leave typed features to ThreadDigit
            p = np.asarray(data[f"stroke_{i:04d}"], dtype=float)
            if p.ndim != 2 or p.shape[1] != 2 or not np.isfinite(p).all():
                raise ValueError("Invalid guide stroke")
            if np.any(p < -0.01) or np.any(p > np.array([ax, ay]) + 0.01):
                raise ValueError("Guide strokes do not fit the registered crop")
            pixels = p * factor + offset
            for a, b, length in zip(pixels[:-1], pixels[1:], np.linalg.norm(np.diff(p, axis=0), axis=1) * width_mm):
                if not 0.1 <= length <= float(cfg["max_stitch_mm"]) + 0.1:
                    continue  # don't use long jumps or repeated needle points
                delta = b - a
                angle = np.arctan2(delta[1], delta[0])
                count = max(2, int(np.ceil(np.linalg.norm(delta))) + 1)
                q = np.rint(np.linspace(a, b, count, endpoint=False)).astype(int)
                xx = q[:, 0].clip(0, shape[1] - 1)
                yy = q[:, 1].clip(0, shape[0] - 1)
                w = (1.0 if layer == 0 else 0.7) * np.linalg.norm(delta) / count
                for m, value in zip(moments, (w * np.cos(2 * angle), w * np.sin(2 * angle), w)):
                    np.add.at(m, (yy, xx), value)
    moments *= mask
    sigma = max(1.0, 0.55 / mm_per_pixel)
    return np.array([cv2.GaussianBlur(a, (0, 0), sigma) for a in moments]), mask


def blend_axes(native, coherence, moments, allowed, strength):
    """Blend supported axes; never change pixels outside the complex fill."""
    if not 0 <= strength <= 1:
        raise ValueError("Guide strength must be between 0 and 1")
    x, y, density = moments
    magnitude = np.hypot(x, y)
    support = np.clip(density / 0.16, 0, 1)
    agreement = np.clip((magnitude / np.maximum(density, 1e-7) - 0.45) / 0.55, 0, 1)
    weight = strength * support * agreement * (1 - 0.7 * np.clip(coherence, 0, 1)) * allowed
    c, s = np.cos(2 * native), np.sin(2 * native)
    dx, dy = x / np.maximum(magnitude, 1e-7), y / np.maximum(magnitude, 1e-7)
    u, v = (1 - weight) * c + weight * dx, (1 - weight) * s + weight * dy
    result = np.where((weight > 0) & (np.hypot(u, v) > 1e-6), 0.5 * np.arctan2(v, u), native)
    return result, weight


def guide_complex_fill(native, coherence, allowed, moments, registered_mask, strength):
    field, weight = blend_axes(native, coherence, moments, allowed & registered_mask, strength)
    count = int(np.count_nonzero(weight > 0.05))
    supported = int(np.count_nonzero(weight > 0))
    if not supported:
        field = native
    return field, {"strength": strength, "guided_pixels": count, "supported_pixels": supported,
                   "fill_pixels": int(allowed.sum()), "applied": bool(supported)}
