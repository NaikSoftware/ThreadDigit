"""Run the spike on every sample and build a static gallery: photo | realistic stitch render | zoom | metrics.

    .venv/bin/python gallery.py [--width-mm 120] [--only cat_vibrissae,husky]

Output: gallery/index.html + gallery/img/*.jpg + gallery/files/*.{dst,pes,emb.svg}
"""
import argparse
import html
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

import render3d  # before eval_fidelity: it puts base/ first on sys.path, whose render3d is the frozen copy
import eval_fidelity

HERE = Path(__file__).parent
SAMPLES = HERE / "samples"
GAL = HERE / "gallery"


def attributions():
    out = {}
    for line in (SAMPLES / "ATTRIBUTION.md").read_text().splitlines():
        m = re.match(r"- `([\w]+)\.(?:jpg|png)` — (.*)", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def jpg(path, img, max_w=None, q=86):
    if max_w and img.shape[1] > max_w:
        s = max_w / img.shape[1]
        img = cv2.resize(img, (max_w, int(img.shape[0] * s)), interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, q])


def pick_fabric(photo, metrics):
    # fabric = the photo's own surround (its background lightness), so the subject keeps the contrast it has in the
    # photo: man's brown skin on a dark fabric read as salmon pink (2026-12-07)
    bg = metrics.get("mask", {}).get("bg_colours") or []
    if bg and not metrics.get("mask", {}).get("synthetic"):
        return "dark" if np.mean([c[0] for c in bg]) < 50 else "light"
    # flat art: light shapes read better on dark fabric and vice versa
    g = cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    centre = g[h // 4: 3 * h // 4, w // 4: 3 * w // 4]
    return "dark" if centre.mean() > 120 else "light"


def zoom_crop(img, fx=0.5, fy=0.45, size=520):
    h, w = img.shape[:2]
    x0 = int(np.clip(fx * w - size / 2, 0, w - size))
    y0 = int(np.clip(fy * h - size / 2, 0, h - size))
    return img[y0:y0 + size, x0:x0 + size]


def run_one(name, width_mm, fabric=None):
    photo_path = next(SAMPLES.glob(f"{name}.*"))
    prefix = HERE / "out" / name
    t0 = time.time()
    r = subprocess.run([sys.executable, str(HERE / "generate.py"), str(photo_path), "--width-mm", str(width_mm),
                        "--out", str(prefix)], capture_output=True, text=True, cwd=HERE)
    if r.returncode:
        return {"name": name, "error": (r.stderr or r.stdout)[-1500:]}
    metrics = json.loads(Path(f"{prefix}_metrics.json").read_text())
    fid = eval_fidelity.evaluate(str(photo_path), f"{prefix}.emb.svg", width_mm)
    metrics.update({k: fid[k] for k in ("de_mean", "detail_corr", "de_mean_r", "detail_corr_r", "lab_gate") if k in fid})
    photo = cv2.imread(str(photo_path))
    fabric = fabric or pick_fabric(photo, metrics)
    real = GAL / "files" / f"{name}_real.png"
    w, h, runs = render3d.read_emb_svg(f"{prefix}.emb.svg")
    render3d.render(w, h, runs, str(real), ppm=12, dark=fabric == "dark")
    render3d.export_machine(w, h, runs, str(GAL / "files" / name))
    (GAL / "files" / f"{name}.emb.svg").write_text(Path(f"{prefix}.emb.svg").read_text())
    rimg = cv2.imread(str(real))
    jpg(GAL / "img" / f"{name}_photo.jpg", photo, 900)
    jpg(GAL / "img" / f"{name}_real.jpg", rimg, 1400)
    jpg(GAL / "img" / f"{name}_zoom.jpg", zoom_crop(rimg), None, 90)
    real.unlink()
    return {"name": name, "metrics": metrics, "fabric": fabric, "secs": round(time.time() - t0, 1)}


KEYS = ["de_mean", "detail_corr", "de_mean_r", "lab_gate", "size_mm", "colors", "stitches", "trims", "color_changes", "runs_per_color", "uncovered_travel_mm",
        "too_long", "stitch_len_median_mm", "stack_p99"]


def page(results, attrib):
    cards = []
    for r in results:
        n = r["name"]
        if "error" in r:
            cards.append(f'<section class="card"><h2>{n}</h2><pre class="err">{html.escape(r["error"])}</pre></section>')
            continue
        m = r["metrics"]
        rows = "".join(f"<tr><th>{k}</th><td>{html.escape(json.dumps(m.get(k)))}</td></tr>" for k in KEYS if k in m)
        cards.append(f"""
<section class="card">
  <h2>{n}</h2>
  <div class="row">
    <figure><img src="img/{n}_photo.jpg" alt="photo {n}"><figcaption>Фото</figcaption></figure>
    <figure><img src="img/{n}_real.jpg" alt="embroidery render {n}"><figcaption>Вишивка (рендер стібків, тканина: {r['fabric']})</figcaption></figure>
  </div>
  <div class="row">
    <figure class="zoom"><img src="img/{n}_zoom.jpg" alt="zoom {n}"><figcaption>Зум</figcaption></figure>
    <div><table>{rows}</table>
      <p class="dl">Файли: <a href="files/{n}.dst">DST</a> · <a href="files/{n}.pes">PES</a> · <a href="files/{n}.emb.svg">.emb.svg</a></p>
      <p class="attr">{html.escape(attrib.get(n, ''))}</p></div>
  </div>
</section>""")
    return f"""<!DOCTYPE html>
<html lang="uk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ThreadDigit — спайк: фото → ручні стібки</title>
<style>
:root{{color-scheme:light dark;--bg:#f6f5f2;--fg:#1d1d1f;--mut:#6b6b70;--card:#fff;--line:#e3e1dc}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151517;--fg:#ececf0;--mut:#9a9aa2;--card:#1e1e21;--line:#2e2e33}}}}
body{{margin:0;font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg)}}
header{{max-width:1200px;margin:0 auto;padding:32px 20px 8px}} h1{{font-size:26px;margin:0 0 6px}}
header p{{color:var(--mut);margin:4px 0;max-width:80ch}}
main{{max-width:1200px;margin:0 auto;padding:12px 20px 60px;display:grid;gap:22px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px}}
.card h2{{margin:0 0 10px;font-size:18px}}
.row{{display:grid;grid-template-columns:1fr 1.4fr;gap:14px;align-items:start;margin-bottom:12px}}
figure{{margin:0}} img{{width:100%;border-radius:8px;display:block}} figcaption{{color:var(--mut);font-size:13px;margin-top:4px}}
.zoom img{{max-width:520px}} table{{border-collapse:collapse;font-size:13px}} th{{text-align:left;color:var(--mut);font-weight:500;padding:2px 12px 2px 0}}
td{{font-family:ui-monospace,monospace}} .attr{{color:var(--mut);font-size:12px}} .err{{white-space:pre-wrap;color:#c33}}
@media (max-width:800px){{.row{{grid-template-columns:1fr}}}}
</style></head><body>
<header><h1>Фото → стібки, схожі на ручні (спайк)</h1>
<p>Кожне зображення пройшло той самий алгоритм без ручних підказок. Праворуч — рендер лише зі списку стібків (без фото під ним):
кожна нитка намальована як скручена нитка з відблиском і тінню, у порядку шиття. Метрики: обрізки, зміни кольору, проходи на колір,
непокриті переходи. Файли DST/PES можна відкрити в Embird.</p></header>
<main>{''.join(cards)}</main></body></html>"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--width-mm", type=float, default=120)
    ap.add_argument("--only", default="")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--all", action="store_true", help="every image in samples/, not just GALLERY.txt")
    a = ap.parse_args()
    for d in ("img", "files"):
        (GAL / d).mkdir(parents=True, exist_ok=True)
    ap_all = a.all
    names = ([p.stem for p in sorted(SAMPLES.glob("*.[jp][pn]g"))] if ap_all
             else (SAMPLES / "GALLERY.txt").read_text().split())
    if a.only:
        names = [n for n in names if n in a.only.split(",")]
    from concurrent.futures import ThreadPoolExecutor  # each image is its own generate.py process
    with ThreadPoolExecutor(a.jobs) as ex:
        results = list(ex.map(lambda n: run_one(n, a.width_mm), names))
    for n, r in zip(names, results):
        print(n, r.get("error", "")[:200] or {k: r["metrics"].get(k) for k in ("colors", "stitches", "trims")},
              r.get("secs"), flush=True)
    (GAL / "results.json").write_text(json.dumps(results, indent=1, default=str))
    (GAL / "index.html").write_text(page(results, attributions()))
    print("gallery:", GAL / "index.html")
