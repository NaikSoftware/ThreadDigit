"""Objective fidelity score of a stitched design vs its source image, to rank competing approaches.

    python eval_fidelity.py IMAGE DESIGN.emb.svg WIDTH_MM [--png side_by_side.png]   -> JSON on stdout
    python eval_fidelity.py --gen base/generate.py --images cat_vibrissae,man,macaw,shapes --out approaches/control
    python eval_fidelity.py --selfcheck

Both images live on one 10 px/mm grid. Inside base/analysis.subject_mask (from the image only):
- de_mean: mean CIE76 dE between render and photo, both Gaussian-blurred sigma 1 mm (fabric showing counts).
- detail_corr: Pearson r of band-pass L (DoG sigma 0.6 mm - 3 mm) of render vs photo; posterisation and noise lower it.
Blurs are mask-normalised, G(x*m)/G(m), so background/fabric outside the mask does not bleed in at the rim.
Stitch metrics are recomputed by stitchcore.metrics() from the .emb.svg (independent of the generator's own report);
the .emb.svg carries no stitch tags, so uncovered_travel_mm comes from the generator's <out>_metrics.json.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "base"))
import analysis as A  # noqa: E402
import stitchcore as sc  # noqa: E402
from render3d import read_emb_svg  # noqa: E402

PPM = 10.0
FABRIC_RGB = (236, 232, 224)  # stitchcore.render's fabric
COLS = ["de_mean", "detail_corr", "colors", "trims", "stitches", "share_1_5mm", "too_short", "too_long", "stack_p99",
        "uncovered_travel_mm"]


def design_from_svg(w, h, runs):
    """Rebuild a stitchcore.Design from read_emb_svg runs (one COLOR_CHANGE per colour switch, TRIM where marked)."""
    rgbs = list(dict.fromkeys(r[0] for r in runs))
    d = sc.Design(w, h, [sc.Thread(c) for c in rgbs])
    trim = False
    for rgb, pts, trim_after in runs:
        ci = rgbs.index(rgb)
        if d._color() != ci:
            d.color(ci)
            trim = False
        d.jump(*pts[0], trim=trim)
        for x, y in pts[1:]:
            d.stitch(x, y)
        trim = trim_after
    return d


def flat_render(w_mm, h_mm, runs, shape, ss=2):
    """Flat threads (0.4 mm, own rgb, sewing order, anti-aliased at ss x) on plain fabric; BGR uint8 of `shape`."""
    S = PPM * ss
    img = np.empty((shape[0] * ss, shape[1] * ss, 3), np.uint8)
    img[:] = FABRIC_RGB[::-1]
    tw = max(1, int(round(0.4 * S)))
    for rgb, pts, _ in runs:
        # shift=4 sub-pixel coords; -0.5 puts mm 0 on the left edge of pixel 0, as cv2.resize does for the photo
        q = np.round((np.asarray(pts) * S - 0.5) * 16).astype(np.int32)
        cv2.polylines(img, [q.reshape(-1, 1, 2)], False, rgb[::-1], tw, cv2.LINE_AA, shift=4)
    return cv2.resize(img, (shape[1], shape[0]), interpolation=cv2.INTER_AREA)


def mblur(x, m, sigma):
    """Mask-normalised Gaussian blur: only pixels inside m contribute."""
    num = cv2.GaussianBlur(x * (m if x.ndim == 2 else m[..., None]), (0, 0), sigma)
    den = np.maximum(cv2.GaussianBlur(m, (0, 0), sigma), 1e-6)
    return num / (den if x.ndim == 2 else den[..., None])


def score(photo_bgr, render_bgr, mask):
    """(de_mean, detail_corr, per-pixel dE map) of render vs photo inside mask; all arrays on one grid."""
    m = mask.astype(np.float32)
    if m.sum() < 1:
        return 0.0, 0.0, np.zeros(mask.shape, np.float32)
    lp, lr = A.lab_of(photo_bgr), A.lab_of(render_bgr)
    de = np.linalg.norm(mblur(lp, m, 1.0 * PPM) - mblur(lr, m, 1.0 * PPM), axis=2)
    bp = [mblur(L[..., 0], m, 0.6 * PPM) - mblur(L[..., 0], m, 3.0 * PPM) for L in (lp, lr)]
    a, b = (x[mask] - x[mask].mean() for x in bp)
    den = float(np.sqrt((a * a).sum() * (b * b).sum()))
    corr = float((a * b).sum() / den) if den > 1e-9 else 0.0
    return float(de[mask].mean()), corr, de * mask


def lab_gate(photo_bgr, render_bgr, mask, bands=(0, 30, 45, 60, 75, 101)):
    """Colour fidelity per photo-lightness band (1 mm blur): mean L*, a*, b* of photo vs render inside each band
    holding >= 5% of the mask. Fails when any band's mean L* is off by more than 8 (the render drifted lighter or
    darker than the skin / fur it stands for)."""
    m = mask.astype(np.float32)
    lp, lr = (mblur(A.lab_of(x), m, PPM) for x in (photo_bgr, render_bgr))
    rows, worst = [], 0.0
    for lo, hi in zip(bands[:-1], bands[1:]):
        sel = mask & (lp[..., 0] >= lo) & (lp[..., 0] < hi)
        if sel.sum() < 0.05 * mask.sum():
            continue
        d = lr[sel].mean(0) - lp[sel].mean(0)
        rows.append([lo, hi, round(float(sel.sum() / mask.sum()), 2), *np.round(d, 1).tolist()])
        worst = max(worst, abs(float(d[0])))
    return dict(ok=worst <= 8.0, max_abs_dL=round(worst, 1), bands_dLab=rows)


def evaluate(image, svg, width_mm, png=None):
    w, h, runs = read_emb_svg(svg)
    if abs(w - width_mm) > 0.5:
        raise SystemExit(f"{svg}: design is {w:.1f} mm wide, expected {width_mm} mm")
    img = cv2.imread(image)
    shape = (int(round(h * PPM)), int(round(w * PPM)))
    photo = cv2.resize(img, (shape[1], shape[0]), interpolation=cv2.INTER_AREA)
    mask = cv2.resize(A.subject_mask(img, width_mm)[0].astype(np.uint8), (shape[1], shape[0]),
                      interpolation=cv2.INTER_NEAREST) > 0
    rend = flat_render(w, h, runs, shape)
    de_mean, corr, demap = score(photo, rend, mask)
    import mask_refine  # the generator's photo mask (leaves, shirt wisps removed): scored there too
    base_m = A.subject_mask(img, width_mm)
    mask_r = mask if base_m[1]["synthetic"] else cv2.resize(mask_refine.refine(img, base_m[0], width_mm).astype(np.uint8),
                                                            (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST) > 0
    de_r, corr_r, _ = score(photo, rend, mask_r)
    m = sc.metrics(design_from_svg(w, h, runs), ppm=PPM)
    gen_json = svg[:-len(".emb.svg")] + "_metrics.json"
    gen = json.load(open(gen_json)) if os.path.exists(gen_json) else {}
    out = {"image": os.path.basename(image), "de_mean": round(de_mean, 2), "detail_corr": round(corr, 3),
           "mask_frac": round(float(mask.mean()), 3), "de_mean_r": round(de_r, 2), "detail_corr_r": round(corr_r, 3),
           "mask_frac_r": round(float(mask_r.mean()), 3), "lab_gate": lab_gate(photo, rend, mask_r), **m,
           "uncovered_travel_mm": gen.get("uncovered_travel_mm"),  # tags are not in the .emb.svg
           "gen_trims": gen.get("trims"), "gen_stack_p99": gen.get("stack_p99")}
    if png:
        heat = cv2.applyColorMap(np.clip(demap * 255 / 40, 0, 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
        cnt = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]
        panels = [photo.copy(), rend.copy(), heat]
        for p in panels:
            cv2.drawContours(p, cnt, -1, (0, 200, 0), 1)
        cv2.putText(panels[2], f"dE {de_mean:.1f}  r {corr:.2f}  (heat 0..40 dE)", (8, 24), cv2.FONT_HERSHEY_SIMPLEX,
                    0.7, (255, 255, 255), 2)
        cv2.imwrite(png, np.hstack(panels))
    return out


def batch(gen, images, out_dir, width_mm):
    os.makedirs(out_dir, exist_ok=True)
    rows = []
    for name in images:
        found = glob.glob(os.path.join(HERE, "samples", name + ".*"))
        image = next((f for f in found if f.lower().endswith((".jpg", ".png"))), None)
        prefix = os.path.abspath(os.path.join(out_dir, name))
        if image is None:
            rows.append({"image": name, "error": "no sample"})
            continue
        with open(prefix + "_gen.log", "w") as log:
            rc = subprocess.run([sys.executable, os.path.abspath(gen), image, "--width-mm", str(width_mm),
                                 "--out", prefix], cwd=HERE, stdout=log, stderr=subprocess.STDOUT).returncode
        if rc != 0 or not os.path.exists(prefix + ".emb.svg"):
            rows.append({"image": name, "error": f"generator exit {rc}, see {prefix}_gen.log"})
            continue
        r = evaluate(image, prefix + ".emb.svg", width_mm, png=prefix + "_fidelity.png")
        json.dump(r, open(prefix + "_fidelity.json", "w"), indent=1)
        rows.append(r)
    lines = ["| image | " + " | ".join(COLS) + " |", "|---" * (len(COLS) + 1) + "|"]
    for r in rows:
        lines.append(f"| {r['image']} | " + (r["error"] if "error" in r else " | ".join(str(r.get(c)) for c in COLS))
                     + " |")
    json.dump(rows, open(os.path.join(out_dir, "fidelity.json"), "w"), indent=1)
    return "\n".join(lines)


def selfcheck():
    rng = np.random.default_rng(0)
    yy, xx = np.mgrid[0:200, 0:300].astype(np.float32)
    base = 128 + 60 * np.sin(xx / 7) * np.cos(yy / 11) + 40 * (xx > 150)
    photo = np.clip(np.stack([base, base * 0.8 + 20, 255 - base], 2), 0, 255).astype(np.uint8)
    mask = np.zeros((200, 300), bool)
    mask[20:180, 30:270] = True
    de, r, _ = score(photo, photo, mask)
    assert de < 1e-3 and r > 0.999, (de, r)
    poster = (photo // 96 * 96 + 48).astype(np.uint8)
    blobs = cv2.resize(rng.normal(0, 40, (20, 30, 1)).astype(np.float32), (300, 200), interpolation=cv2.INTER_NEAREST)
    noisy = np.clip(photo + blobs[..., None], 0, 255).astype(np.uint8)  # mm-scale noise; per-pixel noise blurs away
    shifted = np.roll(photo, 6, axis=1)
    for name, x in (("poster", poster), ("noisy", noisy), ("shifted", shifted)):
        de2, r2 = score(photo, x, mask)[:2]
        assert r2 < 0.95 and de2 > 0.5, (name, de2, r2)
    w, h = 20.0, 10.0
    runs = [((200, 40, 40), [(1, 1), (5, 1), (5, 9)], True), ((200, 40, 40), [(10, 5), (12, 5)], False),
            ((40, 40, 200), [(0.5, 0.5), (6, 0.5)], False)]
    m = sc.metrics(design_from_svg(w, h, runs))
    assert m["trims"] == 1 and m["color_changes"] == 1 and m["colors"] == 2, m
    print("eval_fidelity self-check ok")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image", nargs="?")
    ap.add_argument("svg", nargs="?")
    ap.add_argument("width_mm", nargs="?", type=float)
    ap.add_argument("--png")
    ap.add_argument("--gen")
    ap.add_argument("--images", default="cat_vibrissae,man,macaw,shapes")
    ap.add_argument("--out")
    ap.add_argument("--width-mm", dest="batch_width", type=float, default=120)
    ap.add_argument("--selfcheck", action="store_true")
    a = ap.parse_args()
    if a.selfcheck:
        return selfcheck()
    if a.gen:
        if not a.out:
            ap.error("--gen needs --out")
        return print(batch(a.gen, a.images.split(","), a.out, a.batch_width))
    if not (a.image and a.svg and a.width_mm):
        ap.error("need IMAGE SVG WIDTH_MM, or --gen, or --selfcheck")
    print(json.dumps(evaluate(a.image, a.svg, a.width_mm, a.png), indent=1))


if __name__ == "__main__":
    main()
