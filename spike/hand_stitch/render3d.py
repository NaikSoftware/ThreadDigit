"""Embird-style realistic preview + machine file export, driven only by the .emb.svg stitch file.

    python3 render3d.py out/cat.emb.svg --out out/cat_real.png [--fabric light|dark] [--ppm 12] [--dst --pes]

Each stitch is drawn as a twisted thread tube: dark rim, body, angle-dependent sheen, twist ticks,
needle-hole shading and a soft contact shadow. Reads only manual_stitch polylines (every vertex is a needle drop).
"""
from __future__ import annotations

import argparse
import math
import re
import xml.etree.ElementTree as ET

import cv2
import numpy as np

NS = {"svg": "http://www.w3.org/2000/svg", "ink": "http://inkstitch.org/namespace",
      "emb": "http://thread-digit.app/embroidery/v1"}
LIGHT = math.radians(-45)  # light from the top-left


def read_emb_svg(path):
    root = ET.parse(path).getroot()
    w = float(re.sub("[a-z]", "", root.get("width")))
    h = float(re.sub("[a-z]", "", root.get("height")))
    runs = []  # (rgb, [(x,y)...], trim_after)
    for el in root:
        if el.tag != f"{{{NS['svg']}}}polyline":
            continue
        pts = [tuple(map(float, p.split(","))) for p in el.get("points").split()]
        hexc = el.get("stroke").lstrip("#")
        rgb = tuple(int(hexc[i:i + 2], 16) for i in (0, 2, 4))
        runs.append((rgb, pts, el.get(f"{{{NS['ink']}}}trim_after") == "true"))
    return w, h, runs


def fabric(h, w, dark, seed=1):
    rng = np.random.default_rng(seed)
    base = np.array([28, 28, 30] if dark else [238, 236, 232], np.float32)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    period = 5.0
    weave = np.sin(xx * 2 * np.pi / period) * np.sin(yy * 2 * np.pi / period)  # basket-weave bumps
    amp = 6 if dark else 7
    img = base[None, None, :] + (weave * amp)[..., None] + rng.normal(0, 3, (h, w, 1)).astype(np.float32)
    return np.clip(img, 0, 255)


def render(w_mm, h_mm, runs, out, ppm=12.0, ss=2, dark=False, margin_mm=4.0):
    S = ppm * ss
    W, H = int((w_mm + 2 * margin_mm) * S), int((h_mm + 2 * margin_mm) * S)
    img = fabric(H, W, dark)
    shadow = np.zeros((H, W), np.float32)
    off = margin_mm * S
    tw = 0.42 * S  # thread width on fabric
    rng = np.random.default_rng(7)

    def P(x, y):
        return int(round(x * S + off)), int(round(y * S + off))

    # pass 1: contact shadow of all stitches, blurred, darkens fabric only
    for rgb, pts, _ in runs:
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            a, b = P(x0 + 0.08, y0 + 0.12), P(x1 + 0.08, y1 + 0.12)
            cv2.line(shadow, a, b, 1.0, int(tw * 1.3), cv2.LINE_AA)
    shadow = cv2.GaussianBlur(shadow, (0, 0), tw * 0.6)
    img *= (1 - 0.45 * np.clip(shadow, 0, 1))[..., None]
    img = img.astype(np.uint8)

    # pass 2: threads in sewing order
    t = max(2, int(round(tw)))
    for rgb, pts, _ in runs:
        c = np.array(rgb[::-1], np.float32)
        lum = float(c @ np.array([0.114, 0.587, 0.299]))
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            L = math.hypot(x1 - x0, y1 - y0)
            if L < 1e-3:
                continue
            a, b = P(x0, y0), P(x1, y1)
            ang = math.atan2(y1 - y0, x1 - x0)
            # anisotropic sheen: stitches lying across the light catch more of it
            sheen = 0.55 + 0.45 * abs(math.sin(ang - LIGHT))
            rim = tuple(float(v) for v in c * 0.58)
            body = tuple(float(v) for v in np.clip(c * (0.78 + 0.12 * sheen), 0, 255))
            mid = tuple(float(v) for v in np.clip(c * (1.0 + 0.15 * sheen) + 5, 0, 255))
            # sheen keeps the thread's hue: a strong white mix read dark brown skin as salmon (man, 2026-12-07)
            hl_k = 0.14 + 0.22 * sheen * (1.0 if lum < 200 else 0.6)
            hl = tuple(float(v) for v in np.clip(c * (1 - hl_k) + 255 * hl_k, 0, 255))
            cv2.line(img, a, b, rim, t + max(1, t // 6), cv2.LINE_AA)
            cv2.line(img, a, b, body, t, cv2.LINE_AA)
            cv2.line(img, a, b, mid, max(1, int(t * 0.6)), cv2.LINE_AA)
            # highlight sits off-centre towards the light
            nx, ny = -math.sin(ang), math.cos(ang)
            side = -1 if (nx * math.cos(LIGHT) + ny * math.sin(LIGHT)) > 0 else 1
            o = side * t * 0.12
            cv2.line(img, (int(a[0] + nx * o), int(a[1] + ny * o)), (int(b[0] + nx * o), int(b[1] + ny * o)), hl,
                     max(1, int(t * 0.3)), cv2.LINE_AA)
            # twist ticks: short diagonal darker strokes every ~0.55 mm
            n = int(L / 0.55)
            if n:
                ux, uy = (b[0] - a[0]) / (L * S), (b[1] - a[1]) / (L * S)
                tick = tuple(float(v) for v in c * 0.8)
                ph = rng.random()
                for i in range(n):
                    s = (i + ph) / (n + 0.0001) * L * S
                    cx, cy = a[0] + ux * s, a[1] + uy * s
                    dx, dy = (nx + ux * 0.8) * t * 0.42, (ny + uy * 0.8) * t * 0.42
                    cv2.line(img, (int(cx - dx), int(cy - dy)), (int(cx + dx), int(cy + dy)), tick,
                             max(1, t // 9), cv2.LINE_AA)
            # needle holes: thread dives into fabric
            hole = tuple(float(v) for v in c * 0.35)
            cv2.circle(img, b, max(1, t // 4), hole, -1, cv2.LINE_AA)
    img = cv2.resize(img, (W // ss, H // ss), interpolation=cv2.INTER_AREA)
    cv2.imwrite(out, img)
    return out


def export_machine(w_mm, h_mm, runs, prefix, dst=True, pes=True):
    import pyembroidery as pe
    pat = pe.EmbPattern()
    last_rgb = None
    for rgb, pts, trim in runs:
        if rgb != last_rgb:
            if last_rgb is not None:
                pat.add_command(pe.COLOR_CHANGE)
            pat.add_thread({"color": "#%02x%02x%02x" % rgb})
            last_rgb = rgb
        pat.add_stitch_absolute(pe.JUMP, pts[0][0] * 10, pts[0][1] * 10)  # pyembroidery units = 0.1 mm
        for x, y in pts:
            pat.add_stitch_absolute(pe.STITCH, x * 10, y * 10)
        if trim:
            pat.add_command(pe.TRIM)
    pat.add_command(pe.END)
    outs = []
    if dst:
        pe.write_dst(pat, prefix + ".dst")
        outs.append(prefix + ".dst")
    if pes:
        pe.write_pes(pat, prefix + ".pes")
        outs.append(prefix + ".pes")
    return outs


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("svg")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fabric", choices=["light", "dark"], default="light")
    ap.add_argument("--ppm", type=float, default=12.0)
    ap.add_argument("--machine", action="store_true", help="also write .dst and .pes next to --out")
    a = ap.parse_args()
    w, h, runs = read_emb_svg(a.svg)
    render(w, h, runs, a.out, ppm=a.ppm, dark=a.fabric == "dark")
    print("wrote", a.out)
    if a.machine:
        print("wrote", export_machine(w, h, runs, a.out.rsplit(".", 1)[0]))
