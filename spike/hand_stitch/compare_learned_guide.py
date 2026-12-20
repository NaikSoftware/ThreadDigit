#!/usr/bin/env python3
"""Run a matched, opt-in comparison of ThreadDigit with and without learned direction guidance."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import cv2

from eval_fidelity import evaluate

HERE = Path(__file__).resolve().parent


def reject_reasons(base, guided):
    """No quality win can compensate for extra cuts or colour changes."""
    reasons = []
    for key in ("trims", "color_changes", "too_long"):
        if guided[key] > base[key]:
            reasons.append(f"more {key}")
    for key in ("visible_over6_mm", "fabric", "max_visible_run_mm"):
        if guided[key] > base[key] * 1.05:
            reasons.append(f"worse connective {key}")
    if guided["fabric_show_strict"] > base["fabric_show_strict"] + 0.005:
        reasons.append("worse coverage")
    delta_e = round(guided["de_mean_r"] - base["de_mean_r"], 3)
    detail = round(guided["detail_corr_r"] - base["detail_corr_r"], 3)
    if delta_e > 0.1 or detail < -0.005:
        reasons.append("worse colour or detail")
    if delta_e > -0.1 and detail < 0.005:
        reasons.append("no meaningful fidelity gain")
    return reasons


def summarize(native, fidelity):
    keys = ("trims", "color_changes", "colors", "stitches", "too_long", "fabric_show_strict", "runtime_s")
    return {
        **{k: native[k] for k in keys},
        **{k: native["connective_visibility"][k] for k in ("visible_over6_mm", "fabric", "max_visible_run_mm")},
        **{k: fidelity[k] for k in ("de_mean_r", "detail_corr_r")},
        "thread_rgb": [thread["rgb"] for thread in native["palette"]["threads"]],
        "guide": native.get("learned_guide"),
    }


def run(image, prefix, width, seed, guide=None, strength=None):
    args = [sys.executable, str(HERE / "generate.py"), str(image), "--width-mm", str(width),
            "--seed", str(seed), "--out", str(prefix)]
    if guide is not None:
        args += ["--ea-guide", str(guide), "--ea-guide-strength", str(strength), "--ea-guide-unchecked"]
    else:
        args.append("--no-ea-guide")
    env = os.environ.copy()
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "OPENCV_FOR_THREADS_NUM"):
        env[name] = "1"
    with prefix.with_suffix(".log").open("w") as log:
        subprocess.run(args, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    svg = str(prefix) + ".emb.svg"
    native = json.loads(Path(str(prefix) + "_metrics.json").read_text())
    if "connective_visibility" not in native:
        raise ValueError("This comparator is for complex photo fills, not the unchanged flat-art path")
    return summarize(native, evaluate(str(image), svg, width))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("image", type=Path)
    ap.add_argument("guide", type=Path, help="Directory with mask.png, pattern.npz, sample.json")
    ap.add_argument("--out", required=True, type=Path, help="New output directory")
    ap.add_argument("--width-mm", type=float, default=120)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--strength", type=float, action="append", help="Repeat to test multiple values (default 0.2 and 0.4)")
    a = ap.parse_args()
    if not math.isfinite(a.width_mm) or a.width_mm <= 0 or any(not 0 < w <= 1 for w in (a.strength or [])):
        ap.error("Expected positive physical width and strengths in (0, 1]")
    cv2.setNumThreads(1)
    a.out.mkdir(parents=True)
    base = run(a.image, a.out / "baseline", a.width_mm, a.seed)
    results = []
    for i, w in enumerate(dict.fromkeys(a.strength or [0.2, 0.4]), start=1):
        name = f"guided_{i}"
        result = run(a.image, a.out / name, a.width_mm, a.seed, a.guide, w)
        results.append({"name": name, "strength": w, "metrics": result, "reject_reasons": reject_reasons(base, result)})
    passed = [row for row in results if not row["reject_reasons"]]
    pick = min(passed, key=lambda r: (r["metrics"]["de_mean_r"], -r["metrics"]["detail_corr_r"]))["name"] if passed else "baseline"
    shutil.copyfile(a.out / f"{pick}.emb.svg", a.out / "selected.emb.svg")
    result = {"width_mm": a.width_mm, "seed": a.seed, "baseline": base, "candidates": results, "selected": pick}
    (a.out / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
