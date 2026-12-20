"""Recalculate stitch statistics for the hand_stitch spike and EmbroiderAnything archives.

The SVG reader is for hand_stitch output only. The Flutter preview converter stores
one trim flag on every stroke regardless of the original machine sewing order.
"""

from __future__ import annotations

import argparse
import json
import sys
from itertools import pairwise
from pathlib import Path
from xml.etree import ElementTree

import numpy as np


def _summary(lengths, jumps, *, colors, cuts, drops, loads):
    lengths = lengths[lengths > 0]
    if not np.isfinite(lengths).all() or not np.isfinite(jumps).all():
        raise ValueError("Nonfinite stitch coordinates")
    return {
        "trims": int(cuts),
        "unique_rgb8": int(colors),
        "mean_stitch_mm": float(np.mean(lengths)) if len(lengths) else None,
        "positive_stitches": len(lengths),
        "needle_drops": int(drops),
        "thread_loads": int(loads),
        "color_changes": int(loads - 1),
        "jumps_gt_3mm": int(np.count_nonzero(jumps > 3.0)),
        "jumps_between_runs": len(jumps),
        "p10_stitch_mm": float(np.quantile(lengths, 0.10)) if len(lengths) else None,
        "median_stitch_mm": float(np.median(lengths)) if len(lengths) else None,
        "p90_stitch_mm": float(np.quantile(lengths, 0.90)) if len(lengths) else None,
        "total_stitch_mm": float(lengths.sum()),
    }


def hand_stats(svg):
    """Read the spike's untransformed manual polylines with point values in millimetres."""
    root = ElementTree.parse(svg).getroot()
    if not any(el.get("author") == "thread_digit spike" for el in root.iter()):
        raise ValueError(
            "Expected a hand_stitch SVG. For EmbroiderAnything pass pattern.npz."
        )
    colors, points = set(), []
    cuts = 0
    for polyline in root.findall("{http://www.w3.org/2000/svg}polyline"):
        xy = np.array(
            [pair.split(",") for pair in polyline.attrib["points"].split()], dtype=float
        )
        if xy.shape[1:] != (2,) or not np.isfinite(xy).all() or len(xy) < 2:
            raise ValueError("Invalid hand_stitch polyline")
        colors.add(int(polyline.attrib["stroke"].removeprefix("#"), 16))
        cuts += polyline.get("{http://inkstitch.org/namespace}trim_after") == "true"
        points.append(xy)
    if not points or cuts >= len(points):
        raise ValueError("Missing hand_stitch runs")
    lengths = np.linalg.norm(np.vstack([np.diff(xy, axis=0) for xy in points]), axis=1)
    jumps = np.array([np.linalg.norm(a[-1] - b[0]) for a, b in pairwise(points)])
    # stitchcore opens a run after a trim or a thread load, including the initial load.
    return _summary(
        lengths,
        jumps,
        colors=len(colors),
        cuts=cuts,
        drops=sum(map(len, points)),
        loads=len(points) - cuts,
    )


def pattern_stats(path):
    """Use the original machine command generator, including the last-stitch merge."""
    from embroidery import export

    with np.load(path, allow_pickle=False) as z:
        mm = float(z["scale_mm"].item())
        layers, rgb = z["stroke_layers"], z["stroke_colors"]
        paths = [z[f"stroke_{i:04d}"] for i in range(len(layers))]
    if len(paths) != len(rgb) or not paths or not np.isfinite(mm) or mm <= 0:
        raise ValueError("Invalid pattern size or stroke count")
    if not np.isfinite(rgb).all() or not all(np.isfinite(p).all() for p in paths):
        raise ValueError("Invalid pattern coordinates or RGB")
    pattern = export.build_pattern(paths, rgb, layers, mm)
    commands = np.asarray(pattern.stitches)
    drops = commands[:, 2] == export.STITCH
    # build_pattern records one JUMP before each run. Ignore origin-to-first-run distance.
    starts = np.flatnonzero(commands[:, 2] == export.JUMP)
    ends = np.flatnonzero(drops & ~np.r_[drops[1:], False])
    if len(starts) != len(paths) or len(ends) != len(paths):
        raise ValueError("Unexpected command sequence for this upstream version")
    jumps = (
        np.linalg.norm(commands[starts[1:], :2] - commands[ends[:-1], :2], axis=1) / 10
    )
    delta = np.diff(commands[:, :2], axis=0)[drops[:-1] & drops[1:]]
    lengths = np.linalg.norm(delta, axis=1) / 10
    cuts = np.count_nonzero(commands[:, 2] == export.TRIM)
    loads = len(pattern.threadlist)
    if (
        cuts + loads != len(starts)
        or np.count_nonzero(commands[:, 2] == export.COLOR_BREAK) != loads - 1
    ):
        raise ValueError("Unexpected thread load accounting")
    return _summary(
        lengths,
        jumps,
        colors=len({c.color for c in pattern.threadlist}),
        cuts=cuts,
        drops=drops.sum(),
        loads=loads,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--upstream",
        type=Path,
        help="Checkout of rbischof/EmbroiderAnything for reading NPZ",
    )
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    if args.upstream:
        sys.path.insert(0, str(args.upstream.resolve()))
    for path in args.files:
        if path.suffix == ".npz":
            stats = pattern_stats(path)
        elif path.suffix == ".svg":
            stats = hand_stats(path)
        else:
            parser.error(f"Unsupported input {path}")
        print(
            json.dumps(
                {"file": str(path), **stats}, ensure_ascii=False, allow_nan=False
            )
        )


if __name__ == "__main__":
    main()
