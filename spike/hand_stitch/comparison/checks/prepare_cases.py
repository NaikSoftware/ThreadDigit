"""Run in a checkout containing the PR #5 converter. Generate independent
coordinate expectations from each actual pattern.npz or web reconstruction.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import numpy as np


def prepare(source, dest):
    with np.load(source, allow_pickle=False) as z:
        scale = float(z["scale_mm"].item())
        layers = z["stroke_layers"]
        rgb = [[round(float(c) * 255) for c in row] for row in z["stroke_colors"]]
        points = [np.asarray(z[f"stroke_{i:04}"], float) for i in range(len(layers))]
    n_colors = len({tuple(row) for row in rgb})
    # Apply scale and reflect vertical coordinates before translating to SVG.
    projected = [p * [scale, -scale] for p in points]
    all_points = np.concatenate(projected)
    origin = all_points.min(axis=0)
    size = np.maximum(np.ptp(all_points, axis=0), 0.1)
    case = {
        "archive_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "colors": n_colors,
        "size": size.tolist(),
        "sequences": [
            {"rgb": rgb[i], "xy": (projected[i] - origin).tolist()}
            for i in np.argsort(layers, kind="stable")
        ],
    }
    cmd = [
        sys.executable,
        "tools/embroideranything_to_emb_svg.py",
        str(source),
        str(dest / "design.emb.svg"),
    ]
    result = subprocess.run(cmd, check=False, text=True, capture_output=True)
    case["accepted_by_default"] = result.returncode == 0
    if n_colors > 8:
        if result.returncode == 0 or "limit 8" not in result.stderr:
            raise RuntimeError(
                f"Unexpected default behavior for {source}: {result.stderr}"
            )
        subprocess.run(
            cmd + ["--color-limit", str(n_colors)], check=True, capture_output=True
        )
    elif result.returncode != 0:
        raise RuntimeError(result.stderr)
    root = ElementTree.parse(dest / "design.emb.svg").getroot()
    marks = "{http://inkstitch.org/namespace}trim_after"
    case["trim_markers"] = sum(p.get(marks) == "true" for p in root)
    (dest / "expected.json").write_text(json.dumps(case, separators=(",", ":")))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("archives", type=Path, nargs="+")
    args = parser.parse_args()
    for i, source in enumerate(args.archives):
        if not source.is_file():
            parser.error(f"Missing archive {source}")
        folder = args.output / f"{i:03}_{source.parent.name}"
        folder.mkdir(parents=True)
        prepare(source, folder)
        print(folder, flush=True)


if __name__ == "__main__":
    main()
