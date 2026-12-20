"""Run the original EmbroiderAnything pipeline on CPU with verified DINOv3 ViT-B/16 weights."""

from __future__ import annotations

import argparse
import gc
import json
import sys
from dataclasses import asdict
from pathlib import Path

import numpy as np
import torch

from cpu_features import CPUInference, install
from dino_weights import check


def measure(result, cfg):
    """Run the original CPU-compatible metrics and count nonzero stitches between needle drops."""
    import lpips
    from embroidery import export, metrics

    torch.set_num_threads(1)
    # LPIPS 0.1.4 bundles five legacy calibration tensors. Verify the exact trusted file before decoding.
    path = Path(lpips.__file__).parent / "weights/v0.1/alex.pth"
    check(path, "df73285e35b22355a2df87cdb6b70b343713b667eddbda73e1977e0c860835c0")
    state = torch.load(path, map_location="cpu", weights_only=False)
    if set(state) != {f"lin{i}.model.1.weight" for i in range(5)}:
        raise ValueError("Unexpected LPIPS calibration layer names")
    model = lpips.LPIPS(net="alex", pretrained=False, verbose=False)
    model.load_state_dict(state, strict=False)
    metrics._LPIPS[:] = [model.eval()]

    domain = (result["xaxis"][-1], result["yaxis"][-1])
    pattern = result["pattern"]
    with CPUInference():
        values, _ = metrics.metrics(
            result["strokes"],
            result["colors"],
            result["layers"],
            pattern,
            result["img"],
            result["ind"],
            domain,
            cfg,
        )
    commands = np.asarray(pattern.stitches)
    sewing = commands[:, 2] == export.STITCH
    delta = np.diff(commands[:, :2], axis=0)[sewing[:-1] & sewing[1:]]
    lengths = np.linalg.norm(delta, axis=1) / 10
    positive = lengths[lengths > 0]
    values.update(
        segments=int(result["n_segments"]),
        rgb_colors=len({thread.color for thread in pattern.threadlist}),
        thread_loads=len(pattern.threadlist),
        positive_stitches=len(positive),
        mean_mm=float(positive.mean()) if len(positive) else None,
    )
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--upstream",
        type=Path,
        required=True,
        help="Checkout of rbischof/EmbroiderAnything",
    )
    parser.add_argument(
        "--anyup", type=Path, required=True, help="Checkout of wimmerth/anyup"
    )
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--mask", type=Path, required=True)
    parser.add_argument(
        "--out", type=Path, required=True, help="New output folder on disk"
    )
    parser.add_argument("--palette", type=Path, help="Optional JSON spool palette")
    parser.add_argument("--mm", type=float, default=99.0, help="Long side in mm")
    parser.add_argument(
        "--margin", type=float, default=0.05, help="Relative border around mask"
    )
    parser.add_argument(
        "--test-features",
        action="store_true",
        help="Check tiled vs original AnyUp before the run",
    )
    parser.add_argument(
        "--render",
        action="store_true",
        help="Render the generated 3D threads using Mitsuba 3",
    )
    args = parser.parse_args()
    for path in [
        args.upstream / "embroidery/pipeline.py",
        args.anyup / "anyup/model.py",
        args.image,
        args.mask,
        args.palette,
    ]:
        if path is not None and not path.is_file():
            parser.error(f"Missing {path}")
    if not np.isfinite([args.mm, args.margin]).all() or args.mm <= 0 or args.margin < 0:
        parser.error("Invalid dimensions")
    if args.out.exists():
        parser.error(f"Output already exists: {args.out}")
    sys.path[:0] = [str(args.upstream.resolve()), str(args.anyup.resolve())]
    import cv2
    from embroidery import pipeline

    cv2.setNumThreads(2)
    args.out.mkdir(parents=True)
    cfg = pipeline.Config(
        mm=args.mm, margin=args.margin, palette_file=str(args.palette or ""), formats=()
    )
    install(args.weights.resolve(), args.out, verify=args.test_features)
    result = pipeline.run(str(args.image), str(args.mask), cfg, str(args.out))
    gc.collect()
    summary = {"config": asdict(cfg), "metrics": measure(result, cfg)}
    info = json.dumps(summary, indent=2, allow_nan=False)
    (args.out / "metrics.json").write_text(info + "\n", encoding="utf-8")
    print(info, flush=True)
    if args.render:
        from embroidery import render

        render.main(
            render.Args(
                pattern_dir=str(args.out),
                out=str(args.out / "preview.png"),
                width=860,
                spp=64,
                variant="llvm_ad_rgb",
            )
        )


if __name__ == "__main__":
    main()
