"""Compare a default CPU run against the EmbroiderAnything project data.

The website provides the initial watershed labels as 24-bit IDs in atoms.png.
These are distinct from the final merged segments in fields.npz.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from skimage.morphology import local_minima
from skimage.segmentation import watershed
from sklearn.metrics import adjusted_rand_score


def compare(fields, website):
    from embroidery import segmentation
    from embroidery.pipeline import Config

    cfg = Config()
    ref = json.loads((website / "meta.json").read_text(encoding="utf-8"))
    with np.load(fields, allow_pickle=False) as data:
        mask, strength = data["ind"], data["strength"]
        final_count = int(data["labels"].max())
    if mask.shape != (ref["height"], ref["width"]) or max(mask.shape) != cfg.grid:
        raise ValueError("Mismatch between reference and pattern shape")
    # Repeat only the pre-merge watershed on the strength saved by the tested run.
    core, _ = segmentation._thin_islands(mask, 0.24 / (cfg.mm / (cfg.grid - 1)))
    if not core.any():
        core = mask
    topo = np.where(core, strength, strength.max() + 1.0)
    minima = local_minima(topo, connectivity=2) & core
    _, seeds = cv2.connectedComponents(minima.astype(np.uint8), connectivity=8)
    labels = watershed(topo, seeds, mask=core)
    # Images on the project page are y-down. The working grid is y-up.
    with Image.open(website / "atoms.png") as image:
        rgb = np.asarray(image.convert("RGB"), dtype=np.int32)[::-1]
    reference_labels = (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]
    np.testing.assert_array_equal(reference_labels > 0, core)
    with Image.open(website / "height.png") as image:
        height = np.asarray(image.convert("L"), dtype=int)[::-1]
    observed = strength[core]
    expected = height[core]
    diff = np.abs((observed * 255).astype(int) - expected)
    count = len(np.unique(reference_labels[core]))
    if count != ref["levels"][0]["segments"]:
        raise ValueError("Unexpected reference basin count")
    return {
        "name": ref["name"],
        "test_id": ref["id"],
        "active_pixels": int(core.sum()),
        "edge_corr": float(np.corrcoef(observed, expected)[0, 1]),
        "edge_exact_fraction": float((diff == 0).mean()),
        "edge_max_difference_8bit": int(diff.max()),
        "basins_author": count,
        "basins_cpu": len(np.unique(labels[core])),
        "basins_adjusted_rand_index": float(
            adjusted_rand_score(reference_labels[core], labels[core])
        ),
        "segments_author": ref["levels"][-1]["segments"],
        "segments_cpu": final_count,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fields", type=Path, help="fields.npz from a default run")
    parser.add_argument(
        "reference",
        type=Path,
        help="Directory with meta.json, height.png and atoms.png",
    )
    parser.add_argument("--upstream", required=True, type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.upstream.resolve()))
    print(json.dumps(compare(args.fields, args.reference), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
