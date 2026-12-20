#!/usr/bin/env python3
"""Hybrid photo -> hand-like machine stitches. Flat art goes to typed.py (typed objects, deterministic stitches);
photo features (eyes, nose) are typed satin elements from typed.feature_elements, thin lines run stitches on top.
See out/NOTES_hybrid.md and out/typed/NOTES_typed.md.

    .venv/bin/python generate.py samples/man.jpg --width-mm 120 --out out/man

Photo path, one colour block per thread, sewn dark -> light (= thread index order):
  L0  layered lattice: 0.4 mm flow-aligned streamlines cut into 1.8-3.6 mm stitches, one thread per stitch by Lab
      error diffusion (approaches/layered), small strand trees merged into neighbouring shades.
  L1  correction strokes (approaches/strokes place()): only where the simulated render still misses the photo.
  L2  thin ridge lines bean-stitched with corner-pinned needle points; compact blobs (pupils, catchlights) as small
      satin. Both are carved out of L0 first so lighter L0 strands sewn later cannot bury them.
  Routing: strokes chain() per thread over L0 runs + L1 strokes + L2 pieces: connectors hide under later colours,
      under the thread's own not-yet-sewn runs, or over a similar shade; a trim only when nothing else reaches.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import sys
import time
from contextlib import ExitStack
from zipfile import BadZipFile

import cv2
import numpy as np

from learned_guide import guide_complex_fill, load_moments, resolve_guide, routing_regressions

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "base"))
import analysis as A  # noqa: E402
import mask_refine  # noqa: E402
import generate as G  # noqa: E402  (base/generate.py: this file runs as __main__)
import stitchcore as sc  # noqa: E402
import typed as TY  # noqa: E402  (typed elements: features, deterministic satin/run)


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LY = _load("layered_gen", "approaches/layered/gen.py")
ST = _load("strokes_gen", "approaches/strokes/gen.py")  # also caches Design._color (O(n^2) emit otherwise)
IV = _load("invent_gen", "approaches/invent/gen.py")  # bean_pinned: needle points on polyline corners
P = ST.P  # simulator px/mm (7.5: cv2 thickness 2 draws a 0.4 mm thread)
ENV = lambda k, d: type(d)(os.environ.get(k, d))  # experiments only
L1_ON = ENV("L1", 1)
L2_ON = ENV("L2", 1)
XFLOW = ENV("XFLOW", 0.25)  # sin^2 of 30 deg
PRECOMP = ENV("PRECOMP", 1)
ISLAND_ROUNDS = ENV("ISLAND_ROUNDS", 2)
ISLAND_MM = ENV("ISLAND_MM", 150.0)
BLOB_DL = ENV("BLOB_DL", 15.0)
BLOB_RING = ENV("BLOB_RING", 20.0)
CARVE_MM = ENV("CARVE_MM", 0.5)
LINE_ONLY = ENV("LINE_ONLY", 0.03)  # share of L0 thread below which a line thread leaves L0
SPECK_MM = ENV("SPECK_MM", 8.0)
DOT_MM2 = ENV("DOT_MM2", 1.5)
MAX_BLOBS = ENV("MAX_BLOBS", 12)
BLOB_MAX_MM2 = ENV("BLOB_MAX_MM2", 12.0)
MIN_COLOUR_MM = ENV("MIN_COLOUR_MM", 80.0)
MERGE_ROUNDS = ENV("MERGE_ROUNDS", 8)
ST.SIM_DE = ENV("SIM_DE", 14.0)  # a connector over a shade the diffusion itself could have put there
GROW = ENV("GROW", 1)
L1_ERR = ENV("L1_ERR", 3.0)
PRECOMP_W = ENV("PRECOMP_W", 1.0)
MASK_REFINE = ENV("MASK_REFINE", 1)
FEATS = ENV("FEATS", 1)  # typed feature elements (eyes, nose) carved out of the fur
LINES_LAST = ENV("LINES_LAST", 1)  # whisker threads sewn last, on top
COMP_POLICY = ENV("COMP_POLICY", 1)  # 1: abutting run ends get none (see pull_comp); 0: round-4 rule; 2: region area


_hidden_frac, SOFT = ST.hidden_frac, {}
_offflow = ST.offflow


def hidden_frac(hm, a, b):
    """strokes hidden_frac; a straight connector shown over a similar shade (the `soft` raster) longer than 1.5 mm
    counts only when it runs with the flow (a cross-flow stray reads as a scratch): otherwise chain() routes it."""
    if hm is SOFT.get("soft") and np.linalg.norm(b - a) > 1.5 and _offflow(SOFT["field"], a, b) > XFLOW:
        return 0.0
    return _fast_hidden_frac(hm, a, b)


_LIN = {}


def _fast_hidden_frac(hm, a, b):
    """= strokes hidden_frac (share of samples 1 px apart on a -> b inside hm), without per-call numpy overhead
    (it runs ~500k times per photo)."""
    ax, ay, bx, by = a[0] * P, a[1] * P, b[0] * P, b[1] * P
    n = max(2, int(math.hypot(bx - ax, by - ay)) + 1)
    t = _LIN.get(n)
    if t is None:
        t = _LIN[n] = np.linspace(0, 1, n)
    h, w = hm.shape
    xi = (ax + (bx - ax) * t).astype(np.intp)
    yi = (ay + (by - ay) * t).astype(np.intp)
    np.clip(xi, 0, w - 1, out=xi)
    np.clip(yi, 0, h - 1, out=yi)
    if "over" in STK:  # thread there is already STACK_CAP thick: a connector on it adds a layer, not hidden
        return float(np.count_nonzero(hm[yi, xi] & ~STK["over"][yi, xi])) / n
    return float(np.count_nonzero(hm[yi, xi])) / n


ST.hidden_frac = hidden_frac

STK = {}  # "tot": strand stack (canvas), "load": connective layers committed so far, "over": tot + load >= STACK_CAP
# 0 = off (default): caps 2 and 3 left stack_p99 at 6 and raised trims (man 4 -> 7-8, macaw 3 -> 4-5); see NOTES
STACK_CAP = ENV("STACK_CAP", 0)  # a connector over a pixel already this thick (strands + connectors) is not hidden
OVER_COST = ENV("OVER_COST", 6.0)


def stk_add(Q):
    """Commit hook: connector polyline Q (mm) is sewn: add it to the connective load, refresh `over` locally."""
    if "load" not in STK or len(Q) < 2:
        return
    q = Q * P
    x0, y0 = max(0, int(q[:, 0].min()) - 3), max(0, int(q[:, 1].min()) - 3)
    x1, y1 = min(STK["load"].shape[1], int(q[:, 0].max()) + 4), min(STK["load"].shape[0], int(q[:, 1].max()) + 4)
    if x1 <= x0 or y1 <= y0:
        return
    m = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.polylines(m, [np.round((q - [x0, y0]) * 16).astype(np.int32).reshape(-1, 1, 2)], False, 1, ST.TH, cv2.LINE_8, shift=4)
    w_ = (slice(y0, y1), slice(x0, x1))
    STK["load"][w_] += m
    STK["over"][w_] = STK["tot"][w_].astype(np.int32) + STK["load"][w_] >= STACK_CAP


def route_hidden(hide, soft, a, b, extra=0.0, vis=None):
    """strokes route_hidden plus a stack term: a pixel where strands + connectors already reach STACK_CAP layers
    costs OVER_COST more. Connective thread was a third of all thread and piled on strand hotspots (man: stack >= 6
    pixels held 2.8 strand + 2.5 connector layers; keeping connectors off strand stack > 2 gives p99 5 offline)."""
    d = np.linalg.norm(b - a)
    mg = max(2.0, 0.5 * d) + extra
    x0, y0 = int(max(0, min(a[0], b[0]) - mg) * P), int(max(0, min(a[1], b[1]) - mg) * P)
    x1, y1 = int(min(hide.shape[1], (max(a[0], b[0]) + mg) * P)), int(min(hide.shape[0], (max(a[1], b[1]) + mg) * P))
    hs, ss = hide[y0:y1, x0:x1] > 0, soft[y0:y1, x0:x1] > 0
    cost = np.where(hs, 1.0, np.where(ss, ST.SOFT_COST, 30.0))
    if "over" in STK:
        cost = cost + OVER_COST * STK["over"][y0:y1, x0:x1]
    ia = (min(int(a[1] * P) - y0, cost.shape[0] - 1), min(int(a[0] * P) - x0, cost.shape[1] - 1))
    ib = (min(int(b[1] * P) - y0, cost.shape[0] - 1), min(int(b[0] * P) - x0, cost.shape[1] - 1))
    path, c = ST.route_through_array(cost, ia, ib, fully_connected=True, geometric=True)
    path = np.array(path)
    pc = np.where(hs, 1.0, np.where(ss, ST.SOFT_COST, 30.0))[path[:, 0], path[:, 1]]
    if (pc >= 30).sum() > (vis or ST.VIS_MM) * P or ((pc > 1) & (pc < 30)).sum() > ST.SOFT_MAX_MM * P or \
            len(path) > 3 * d * P + 20 + 2 * extra * P:
        return None
    Q = (path[:, ::-1].astype(float) + [x0, y0] + 0.5) / P
    Q[0], Q[-1] = a, b
    cov = np.maximum(hide, soft)
    out, cur, i = [], a, 0
    while i < len(Q) - 1:
        j = i + 1
        while j + 1 < len(Q) and np.linalg.norm(Q[j + 1] - cur) <= G.TRAVEL_MAX and \
                hidden_frac(cov, cur, Q[j + 1]) >= min(0.95, hidden_frac(cov, cur, Q[j]) - 1e-6):
            j += 1
        cur, i = Q[j], j
        out.append(cur)
    out[-1] = b
    return G.clean(np.vstack([a, out]), 1.0)[1:]


ST.route_hidden = route_hidden


def _chain_with_commit_hook():
    """strokes chain() with one line added: every committed connector goes to stk_add (the stack budget sees it
    before the next connector of the same thread is chosen)."""
    import inspect
    src = inspect.getsource(ST.chain).replace("def chain(", "def chain_stk(")
    anchor = '        if kind == "trim" and not seq:\n'
    assert anchor in src, "strokes chain() changed: update the hook"
    src = src.replace(anchor, '        if kind in ("travel", "soft_travel", "plain"):\n'
                      '            stk_add(np.vstack([cur, t]) if t is not None else np.vstack([cur, p[0]]))\n' + anchor)
    ST.stk_add = stk_add
    exec(src, ST.__dict__)
    return ST.chain_stk


chain = _chain_with_commit_hook()


comp_mm = G.comp_mm  # clamp(0.1 + 0.015 sqrt(area_mm2), 0.1, 0.6)


def thread_labs(labs):
    """Lab of each thread after the uint8 RGB round trip (what is actually sewn and rendered)."""
    rgbs = [A.lab2rgb(c) for c in labs]
    return rgbs, np.array([ST.lab_rgb(r) for r in rgbs], np.float32)


def seed_canvas(cv, per):
    """Put every L0 run on the simulator at once (counts, top colour, residuals), as if sewn in index order."""
    H, W = cv.H, cv.W
    r = int(round(ST.NEAR_MM * P))
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    cv.tot[:] = 0
    for k in range(cv.K):
        m = np.zeros((H, W), np.uint8)
        q = [np.round(p * P * 16).astype(np.int32).reshape(-1, 1, 2) for p in per.get(k, [])]
        if q:
            cv2.polylines(m, q, False, 1, ST.TH, cv2.LINE_8, shift=4)
        cv.cnt[k] = m
        cv.tot += m
        cv.top[m > 0] = k
        cv.near[cv2.dilate(m, ker) > 0] = k
    cv.V = np.where(cv.top[..., None] >= 0, cv.C[cv.top], cv.C[cv.K]).astype(np.float32)
    D = (cv.V - cv.photo) * cv.m[..., None]
    cv.r1 = cv._b(D, 0) / cv.Gm[0][..., None]
    cv.q1 = cv._b(cv.m[..., None] * cv.r1 / cv.Gm[0][..., None], 0)
    cv.r6 = cv._b(np.ascontiguousarray(D[..., 0]), 1) / cv.Gm[1]
    cv.q6 = cv._b(cv.m * cv.r6 / cv.Gm[1], 1)


def lattice(mask, theta, s, rng, lab, log):
    """Layered lattice: strands cut into stitches; per stitch the Lab target and the 1 mm photo colour."""
    h, w = mask.shape
    lines = LY.lattice(mask, theta, s, rng, lab)
    pieces = [(li, p[i], p[i + 1]) for li, p in enumerate(lines) for i in range(len(p) - 1)]
    Tl = cv2.GaussianBlur(lab, (0, 0), max(0.7, 0.3 / s))
    Tw = cv2.GaussianBlur(lab, (0, 0), 1.0 / s)
    samp = lambda im, Q: im[np.clip((Q[:, 1] / s).astype(int), 0, h - 1), np.clip((Q[:, 0] / s).astype(int), 0, w - 1)]
    A_ = np.array([a for _, a, _ in pieces])
    B_ = np.array([b for _, _, b in pieces])
    T = np.mean([samp(Tl, A_ + (B_ - A_) * t) for t in (0.2, 0.5, 0.8)], 0)
    log(f"L0 lattice: {len(lines)} strands, {len(pieces)} stitches")
    return pieces, T, samp(Tw, (A_ + B_) / 2)


def candidates(T, Tw, C, skip=()):
    """Shades a stitch may take: threads within CAND_DE of its best thread (one base colour's family)."""
    dw = np.minimum(np.linalg.norm(Tw[:, None] - C[None], axis=2), np.linalg.norm(T[:, None] - C[None], axis=2))
    dw[:, list(skip)] = 1e9
    return [np.nonzero(r <= r.min() + LY.CAND_DE)[0] for r in dw]


def find_blobs(lab, mask, s, log):
    """Compact high-contrast blobs (pupils, nostrils, catchlights, dots): L* differs >= BLOB_DL from its 1.5 mm
    surroundings, area 0.3-40 mm2, solidity >= 0.85, elongation <= 8 with width >= 0.8 mm, ring contrast >= 15 dE,
    and not one of a crowd (>= 2 similar blobs within 6 mm: seeds, texture = L0's job). -> [dict(m, off, c, ang, area)]"""
    L = lab[..., 0]
    bg = cv2.GaussianBlur(L, (0, 0), 1.5 / s)
    rr = max(1, int(round(0.6 / s)))
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rr + 1, 2 * rr + 1))
    d = max(2, int(round(0.5 / s)))
    opn = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (d, d))
    out = []
    for sg in (-1, 1):
        m = ((sg * (L - bg) > BLOB_DL) & mask).astype(np.uint8)
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, opn)  # cuts a pupil off the thin dark rim around the eye
        n, cl, st, cen = cv2.connectedComponentsWithStats(m, connectivity=8)
        for i in range(1, n):
            x, y, bw, bh, npx = st[i]
            area = npx * s * s
            if not 0.3 <= area <= BLOB_MAX_MM2:
                continue
            x0, y0 = max(0, x - 2 * rr), max(0, y - 2 * rr)
            crop = (cl[y0:y + bh + 2 * rr, x0:x + bw + 2 * rr] == i).astype(np.uint8)
            cnt = max(cv2.findContours(crop, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=cv2.contourArea)
            hull = cv2.convexHull(cnt)
            if npx / max(1.0, cv2.contourArea(hull) + 0.5 * cv2.arcLength(hull, True)) < 0.85:
                continue  # solidity (hull area + half its rim: small pixel blobs are not penalised for their outline)
            (_, _), (rw, rh), _ = cv2.minAreaRect(cnt)
            if min(rw, rh) * s < 0.8 or max(rw, rh) / max(min(rw, rh), 1) > 8:
                continue
            inner = lab[y0:y0 + crop.shape[0], x0:x0 + crop.shape[1]][crop > 0]
            ring = (cv2.dilate(crop, ker) > 0) & (crop == 0)
            ring_lab = lab[y0:y0 + crop.shape[0], x0:x0 + crop.shape[1]][ring]
            c = np.median(inner, 0) if sg < 0 else inner[np.argsort(inner[:, 0])[int(0.8 * (len(inner) - 1))]]
            ct = float(np.linalg.norm(c - ring_lab.mean(0)))
            if ct < BLOB_RING:
                continue
            mo = cv2.moments(crop, True)
            ang = 0.5 * math.atan2(2 * mo["mu11"], mo["mu20"] - mo["mu02"]) + math.pi / 2  # stitches across the long axis
            out.append(dict(m=crop > 0, off=(x0, y0), c=c, ang=ang, area=area, ctr=cen[i] * s, sg=sg, score=ct * math.sqrt(area)))
    keep = []
    for b in out:
        crowd = sum(1 for o in out if o is not b and o["sg"] == b["sg"] and np.linalg.norm(o["ctr"] - b["ctr"]) < 6.0
                    and np.linalg.norm(o["c"] - b["c"]) < 15)
        if crowd < 2:
            keep.append(b)
    keep = sorted(keep, key=lambda b: -b["score"])[:MAX_BLOBS]  # details are few: the strongest ones (eyes, nostrils)
    log(f"blobs: {len(keep)} kept of {len(out)} candidates")
    return keep


def thread_for(c, labs, far=12.0, max_total=12):
    """Existing thread within `far` dE of colour c, else a new thread (the list object is the thread's identity)."""
    d = [A.de76(c, x) for x in labs]
    k = int(np.argmin(d))
    if d[k] <= far or len(labs) >= max_total:
        return labs[k]
    labs.append([float(v) for v in c])
    return labs[-1]


def l2_pieces(lines, blobs, s):
    """[(thread ref, needle points mm, tag)]: corner-pinned bean lines root -> tip -> root, satin blobs."""
    out = []
    for ref, q in lines:  # running stitch root -> tip -> root (user: whiskers are plain run stitches)
        if G.arclen(q)[-1] >= 1.5:
            out.append((ref, G.inside_design(TY.run_there_and_back(q)), "run"))
    for b in blobs:
        if b["area"] < DOT_MM2:  # a speck (catchlight, dot): one bean stitch along its long axis, not a satin square
            ys, xs = np.nonzero(b["m"])
            c = (np.array([xs.mean(), ys.mean()]) + b["off"] + 0.5) * s
            u = np.array([math.cos(b["ang"] - math.pi / 2), math.sin(b["ang"] - math.pi / 2)])
            half = max(0.5, 0.5 * math.sqrt(b["area"] * 2))
            z = np.array([c - u * half, c + u * half, c - u * half, c + u * half])
        else:
            z = G.satin(b["m"], s, b["ang"], comp_mm(b["area"]), off=b["off"])
        if z is not None and len(z) >= 2:
            out.append((b["ref"], G.inside_design(z), "satin"))
    return out


def assign(pieces, T, cand_of, C, theta, s, log, merge=True):
    """Thread per stitch: Lab error diffusion, then small strand trees merged into neighbouring shades."""
    col = LY.diffuse(pieces, T, cand_of, C)
    if not merge:
        return col
    col, moved = LY.merge_small_trees(pieces, col, T, cand_of, C, field=(theta, s), rounds=MERGE_ROUNDS)
    log(f"L0 assign: {moved} stitches moved by small-tree merge")
    return col


def pull_comp(per, mask, s, abut=None, carve=None):
    """Pull compensation per run end, comp_mm(area of the end's element):
    - an end on the subject outline: its mask component (the whole blended fill is the element);
    - an end abutting the next / previous run on the same strand (another shade continues there): none, the runs
      share the needle hole (an overlap there is a 0.5-1 mm stitch back over the neighbour and a layer of stack);
    - an end at a carved detail corridor (whisker, ridge line): the minimum 0.1 mm, so it cannot bury the line;
    - any other interior end (a strand stopping beside its neighbour inside the fill): the run's own area (~0.12 mm).
      COMP_POLICY=2 used the thread's connected colour region there (up to 0.6 mm): husky de 4.18 -> 4.40 and
      trims 8 -> 14, so it is off. COMP_POLICY=0 = the round-4 rule (abutting ends pushed too).
    Logs (kind, area, comp) per element."""
    h, w = mask.shape
    _, lblm, stm, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    dist_in = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5) * s
    near_carve = (cv2.dilate(carve, np.ones((3, 3), np.uint8), iterations=max(1, int(round(0.6 / s)))) > 0) \
        if carve is not None and carve.any() else np.zeros((h, w), bool)
    log_ = {}
    for k, rs in per.items():
        reg = None
        if COMP_POLICY == 2:  # thread k's connected regions (runs dilated to 0.6 mm), area in mm2
            rm = np.zeros((h, w), np.uint8)
            cv2.polylines(rm, [np.round(p / s * 4).astype(np.int32).reshape(-1, 1, 2) for p in rs], False, 1,
                          max(1, int(round(0.6 / s))), shift=2)
            _, reg, rst, _ = cv2.connectedComponentsWithStats(rm, connectivity=8)
            ra = rst[:, cv2.CC_STAT_AREA] * s * s
        e = log_.setdefault(k, dict(runs=0, area_mm2=0.0, elements={}, ends_none=0))
        for i, p in enumerate(rs):
            a = float(G.arclen(p)[-1]) * 0.4
            cs = []
            for j, q in enumerate((p[0], p[-1])):
                yi, xi = min(h - 1, int(q[1] / s)), min(w - 1, int(q[0] / s))
                if dist_in[yi, xi] <= 0.8 and lblm[yi, xi] > 0:
                    el = ("outline", int(lblm[yi, xi]), float(stm[lblm[yi, xi], cv2.CC_STAT_AREA] * s * s))
                elif COMP_POLICY and abut is not None and abut[k][i][j]:
                    cs.append(0.0)
                    e["ends_none"] += 1
                    continue
                elif COMP_POLICY and near_carve[yi, xi]:
                    el = ("corridor", 0, 0.0)
                elif COMP_POLICY == 2:
                    el = ("region", int(reg[yi, xi]), float(ra[reg[yi, xi]]))
                else:
                    el = ("run", i, a)
                cs.append(comp_mm(el[2]))
                e["elements"][el[:2]] = (round(el[2], 1), round(cs[-1], 3))
            rs[i] = LY.push_ends(p, *cs)
            e["runs"] += 1
            e["area_mm2"] += a
    for e in log_.values():  # per element (kind, area mm2, comp mm), largest first
        e["elements"] = sorted(([k_[0], *v] for k_, v in e["elements"].items()), key=lambda x: -x[1])[:12]
        e["area_mm2"] = round(e["area_mm2"], 1)
    return log_


def connective_visibility(design, labs_rgb, ppm=10.0):
    """Honest connector report (stitchcore's uncovered_travel_mm sees only tag 'travel'): every connector / travel
    sample (0.1 mm) not covered by a later real stitch, binned by contrast with the real stitch beneath it (or fabric);
    max_visible_run_mm = longest stretch along one connective chain showing > 6 dE."""
    H, W = int(design.height_mm * ppm) + 1, int(design.width_mm * ppm) + 1
    segs = list(sc.segments(design))
    real = np.full((H, W), -1, np.int32)
    th = max(1, int(round(0.4 * ppm)))
    for n, (x0, y0, x1, y1, c, tag, _) in enumerate(segs):
        if tag not in ("connector", "travel"):
            cv2.line(real, (int(x0 * ppm), int(y0 * ppm)), (int(x1 * ppm), int(y1 * ppm)), n, th)
    lab = np.array([ST.lab_rgb(r) for r in labs_rgb] + [ST.lab_rgb(ST.FABRIC[0])], np.float32)
    col = np.array([c for *_, c, _, _ in segs] + [-1])
    bins = dict(hidden=0.0, de_under6=0.0, de6_14=0.0, de_over14=0.0, fabric=0.0)
    run, best, prev_i, per_c = 0.0, 0.0, -2, {}
    for n, (x0, y0, x1, y1, c, tag, i) in enumerate(segs):
        if tag not in ("connector", "travel"):
            continue
        if i != prev_i + 1:
            run = 0.0
        prev_i = i
        L = math.hypot(x1 - x0, y1 - y0)
        k = max(2, int(L * ppm) + 1)
        xs = np.clip((np.linspace(x0, x1, k) * ppm).astype(int), 0, W - 1)
        ys = np.clip((np.linspace(y0, y1, k) * ppm).astype(int), 0, H - 1)
        o = real[ys, xs]
        dl = L / k
        hid = o > n
        bins["hidden"] += hid.sum() * dl
        fab = (o < 0)
        bins["fabric"] += fab.sum() * dl
        de = np.linalg.norm(lab[col[np.where(o < 0, len(segs), o)]] - lab[c], axis=1)
        vis = ~hid & ~fab
        bins["de_under6"] += (vis & (de < 6)).sum() * dl
        bins["de6_14"] += (vis & (de >= 6) & (de < 14)).sum() * dl
        bins["de_over14"] += (vis & (de >= 14)).sum() * dl
        shows = (~hid & (fab | (de >= 6))).mean() * L
        per_c[c] = per_c.get(c, 0.0) + shows
        run = run + shows if shows > 0.5 * L else 0.0
        best = max(best, run)
    out = {k: round(v) for k, v in bins.items()}
    out["visible_over6_mm"] = out["de6_14"] + out["de_over14"] + out["fabric"]
    out["max_visible_run_mm"] = round(best, 1)
    out["visible_over6_by_thread"] = {f"c{c + 1}": round(v) for c, v in sorted(per_c.items())}
    return out


def abut_flags(pieces, col):
    """Per thread, per run (LY.runs_of order): (start abuts another run on its strand, end abuts one)."""
    out = {}
    for r in LY.run_index(pieces, col):
        st_ = r[0] > 0 and pieces[r[0] - 1][0] == pieces[r[0]][0]
        en_ = r[-1] + 1 < len(pieces) and pieces[r[-1] + 1][0] == pieces[r[-1]][0]
        out.setdefault(int(col[r[0]]), []).append((st_, en_))
    return out


def route(cv, pieces_of, fields, pos, log, tags_of=None, cache=None):
    """strokes chain() per thread in index (= sewing) order. `cache` (thread -> previous result with the same pieces)
    is reused instead of routing again (island rounds change a few threads only)."""
    blocks, rstats, groups, new_cache = [], dict(straight=0, routed=0, trim=0, travel_mm=0.0), {}, {}
    STK.clear()
    if STACK_CAP:
        STK.update(tot=np.minimum(cv.tot, 50).astype(np.int32), load=np.zeros((cv.H, cv.W), np.int32))
        STK["over"] = STK["tot"] >= STACK_CAP
    for k in range(cv.K):
        ps = pieces_of.get(k, [])
        if not ps:
            continue
        sig = (len(ps), round(sum(float(G.arclen(p)[-1]) for p in ps), 1))
        if cache and k in cache and cache[k]["sig"] == sig:
            c_ = new_cache[k] = dict(cache[k], hit=True)
            for i, cn in enumerate(c_["block"]["conns"]):
                if i and cn is not None and cn[0] != "trim":
                    stk_add(np.vstack([c_["block"]["seq"][i - 1]["pts"][-1], cn[1] if cn[1] is not None else c_["block"]["seq"][i]["pts"][:1]]))
        else:
            c_ = new_cache[k] = route_one(cv, k, ps, fields, pos, log, tags_of)
            c_["sig"] = sig
        for a, v in c_["stats"].items():
            rstats[a] = rstats.get(a, 0) + v if a != "vis_hist" else rstats.get(a, []) + v
        groups[k] = c_["groups"]
        blocks.append(c_["block"])
    vh = np.array(rstats.pop("vis_hist", [0.0]))
    rstats["vis_conn_n"] = len(vh)
    return blocks, {k: round(float(v), 1) for k, v in rstats.items()}, groups, new_cache


def route_one(cv, k, ps, fields, pos, log, tags_of):
    """chain() one thread; log its trims (jump mm, same or other hide component) and the run groups between trims."""
    rstats = dict(straight=0, routed=0, trim=0, travel_mm=0.0)
    r_ = int(round(ST.NEAR_MM * P))
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r_ + 1, 2 * r_ + 1))
    hide = cv.hide(k).astype(np.uint8)
    _, comp = cv2.connectedComponents(cv2.dilate(hide, ker))
    lab_ = [int(comp[min(cv.H - 1, int(p[len(p) // 2][1] * P)), min(cv.W - 1, int(p[len(p) // 2][0] * P))]) for p in ps]
    t0 = rstats["trim"]
    SOFT.update(soft=hide, field=fields["fine"])
    seq, conns = chain(ps, lab_, hide, cv.top > k, pos, rstats, fields["fine"])
    tr = []
    for i, cn in enumerate(conns):
        if cn is not None and cn[0] == "trim":
            a, b = seq[i - 1]["pts"][-1], seq[i]["pts"][0]
            ca, cb = (int(comp[min(cv.H - 1, int(q[1] * P)), min(cv.W - 1, int(q[0] * P))]) for q in (a, b))
            tr.append((round(float(np.linalg.norm(b - a)), 1), "same" if ca == cb else "x"))
    log(f"colour {k}: {len(ps)} pieces in {len(set(lab_))} hide components, {rstats['trim'] - t0} trims", tr)
    key = {}
    for j, p in enumerate(ps):
        key[(tuple(p[0]), tuple(p[-1]))] = j
        key[(tuple(p[-1]), tuple(p[0]))] = j
    g = [[]]
    for ch, cn in zip(seq, conns):
        if cn is not None and cn[0] == "trim":
            g.append([])
        g[-1].append(key.get((tuple(ch["pts"][0]), tuple(ch["pts"][-1])), -1))
    for ch in seq:
        j = key.get((tuple(ch["pts"][0]), tuple(ch["pts"][-1])), -1)
        if tags_of and j >= 0:
            ch["tags"] = [tags_of[k][j]] * len(ch["pts"])
    return dict(block=dict(color=k, seq=seq, conns=conns), groups=g, stats=rstats)


def recolour(pieces, col, T, cand_of, C, idx, k):
    """Stitches idx of thread k take the candidate shade (else any thread within 30 dE) that already has a stitch
    within 2 mm, closest to their photo colour (layered merge_small_trees' rule): they join that thread's body."""
    mids = np.array([(a + b) / 2 for _, a, b in pieces])
    kd = LY.cKDTree(mids)
    near = {int(col[j]) for q in idx for j in kd.query_ball_point(mids[q], 2.0)} - {k}
    t = T[idx].mean(0)
    de = {c: float(np.linalg.norm(C[c] - t)) for c in near}
    alt = [c for c in cand_of[idx[0]] if c in near] or list(near)
    if alt:
        col[idx] = min(alt, key=de.get)
        return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--width-mm", type=float, default=120)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    guides = ap.add_mutually_exclusive_group()
    guides.add_argument("--ea-guide", metavar="SAMPLE_DIR",
                        help="Override automatic guide discovery with a registered sample directory")
    guides.add_argument("--no-ea-guide", action="store_true",
                        help="Use native directions only, even when a registered guide is available")
    ap.add_argument("--ea-guide-strength", type=float, default=0.2,
                    help="Maximum influence of the learned direction guide (0–1)")
    ap.add_argument("--ea-guide-unchecked", action="store_true",
                    help="Export the guided candidate without the routing guard (for comparisons only)")
    args = ap.parse_args()
    if not 0 <= args.ea_guide_strength <= 1:
        ap.error("--ea-guide-strength must be between 0 and 1")
    t0 = time.time()
    log = lambda *a: print(f"[{time.time() - t0:6.1f}s]", *a, flush=True)
    img = cv2.imread(args.image)
    if img is None:
        ap.error(f"Cannot read image: {args.image}")
    mask, minfo = A.subject_mask(img, args.width_mm)
    if minfo["synthetic"]:  # never load or apply the guide to typed flat artwork
        log("flat art -> typed.py")
        design, info, tmap = TY.main_flat(img, mask, minfo, args.width_mm / img.shape[1], args, log)
        info["mask"] = minfo
        return TY.finish(design, info, tmap, img, args, t0)
    if MASK_REFINE:  # drop hanging scene parts (leaves, shirt wisps) and thin appendages
        mask = mask_refine.refine(img, mask, args.width_mm)

    guide = None
    if not args.no_ea_guide and args.ea_guide_strength:
        resources = resolve_guide(args.image, args.ea_guide)
        # Only registration/discovery errors belong to the guide. Algorithm errors
        # after registration still fail the run instead of silently changing output.
        with ExitStack() as stack:
            try:
                directory, source = stack.enter_context(resources)
            except (BadZipFile, OSError, KeyError, ValueError) as exc:
                log(f"learned guide unavailable: {exc}; using native directions")
                directory = source = None
            if directory is not None:
                try:
                    moments, registered_mask = load_moments(
                        directory, args.image, mask.shape, args.width_mm / img.shape[1])
                    guide = (moments, registered_mask, source)
                except (BadZipFile, OSError, KeyError, ValueError) as exc:
                    if source != "archive":
                        ap.error(str(exc))
                    log(f"learned guide unavailable: {exc}; using native directions")
            elif source is None:
                log("no registered guide; using native directions")

    design, m = plan_photo(img, mask, minfo, args, log, guide)
    if guide is not None and m["learned_guide"]["supported_pixels"] and not args.ea_guide_unchecked:
        log("checking native routing budget")
        native, native_m = plan_photo(img, mask, minfo, args, log)
        regressions = routing_regressions(native_m, m)
        info = m["learned_guide"]
        info.update(applied=not regressions, routing_regressions=regressions,
                    candidate_trims=m["trims"], native_trims=native_m["trims"],
                    candidate_color_changes=m["color_changes"], native_color_changes=native_m["color_changes"])
        if regressions:
            log(f"keeping native plan: guided plan increased {', '.join(regressions)}")
            design, m = native, native_m
        m["learned_guide"] = info
    write_photo(design, m, img, args, t0)


def plan_photo(img, mask, minfo, args, log, guide=None):
    h, w = img.shape[:2]
    s = args.width_mm / w
    W, H = args.width_mm, h * s
    SOFT.clear()
    STK.clear()
    rng = np.random.default_rng(args.seed)
    cv2.setRNGSeed(args.seed)
    G.BOUNDS[:] = [W, H]
    lab = A.lab_of(img)
    cols, _, K, extra = A.palette(lab, mask, seed=args.seed, s=s)
    labs = [list(map(float, c)) for c in cols]
    added = LY.mix_gaps(lab, mask, s, labs, max_total=12)
    theta, theta_fine, coh = LY.blend_field(img, s)
    log(f"palette K={K} +{extra} detail +{added} unmixable -> {len(labs)} threads")

    # L2 details first: their footprint is carved out of L0 (a dark detail in an early block would be buried by the
    # lighter L0 strands sewn after it)
    lines, blobs, line_only, feat_only = [], [], set(), set()
    if L2_ON:
        n0 = len(labs)
        # thin lines (whiskers, lashes): own line-only thread per colour, sewn LAST on top as running stitch
        own = {}
        for k, q in LY.ridge_lines(img, mask, s, theta_fine, coh, lab, labs):
            if k not in own:
                own[k] = labs[k] if k >= n0 else [float(v) for v in labs[k]]
                if k < n0:
                    labs.append(own[k])
            lines.append((own[k], q))
        line_only = {id(c) for c in own.values()}
        feats = TY.feature_elements(lab, mask, s, log) if FEATS else []
        feat_px = np.zeros(mask.shape, bool)
        for f in feats:
            x0, y0 = f["off"]
            feat_px[y0:y0 + f["m"].shape[0], x0:x0 + f["m"].shape[1]] |= f["m"]
            for n_ in f["nested"]:
                feat_px[y0:y0 + n_["m"].shape[0], x0:x0 + n_["m"].shape[1]] |= n_["m"]
        blobs = [b for b in find_blobs(lab, mask, s, log)  # a blob inside a feature is the feature's nested part
                 if not feat_px[min(mask.shape[0] - 1, int(b["ctr"][1] / s)), min(mask.shape[1] - 1, int(b["ctr"][0] / s))]]
        for b in blobs:
            b["ref"] = thread_for(b["c"], labs)
        n1 = len(labs)
        fown = []  # features share threads only with each other: a fur strand of the same thread would travel into
        # the iris on top of darker fur already sewn (seen on the cat: olive connector across the eye)

        def feat_thread(c):
            near = [r for r in fown if A.de76(c, r) <= 8.0]
            if near:
                return near[0]
            if len(labs) >= 12:
                return thread_for(c, labs)  # palette full: share (may show a connector)
            labs.append([float(v) for v in c])
            fown.append(labs[-1])
            return labs[-1]
        fpieces = [(feat_thread(c), p, tg) for c, p, tg, _ in TY.feature_pieces(feats, s)]
        feat_only = {id(c) for c in fown}
        log("feature threads:", [(np.round(c).astype(int).tolist(), np.round(r).astype(int).tolist()) for (c, _, _, _), (r, _, _)
                                 in zip(TY.feature_pieces(feats, s), fpieces)])
        log(f"L2: {len(lines)} ridge lines (on top), {len(feats)} features ({len(fpieces)} typed pieces), {len(blobs)} blobs, "
            f"+{len(labs) - n0} threads")
    carve = np.zeros(mask.shape, np.uint8)
    if L2_ON:
        carve |= cv2.dilate(feat_px.astype(np.uint8), np.ones((3, 3), np.uint8))
    for b in blobs:
        x0, y0 = b["off"]
        sub = carve[y0:y0 + b["m"].shape[0], x0:x0 + b["m"].shape[1]]
        sub |= cv2.dilate(b["m"].astype(np.uint8), np.ones((3, 3), np.uint8))[:sub.shape[0], :sub.shape[1]]
    l2 = l2_pieces(lines, blobs, s) + (fpieces if L2_ON else [])
    fill = mask & (carve == 0)
    guide_info = None
    if guide is not None:
        moments, registered_mask, source = guide
        theta, guide_info = guide_complex_fill(theta, coh, fill, moments, registered_mask, args.ea_guide_strength)
        guide_info["source"] = source
        log(f"learned guide: {guide_info['guided_pixels']} / {guide_info['fill_pixels']} complex-fill pixels")
    pieces, T, Tw = lattice(fill, theta, s, rng, lab, log)

    shape = (int(round(H * P)), int(round(W * P)))
    photo = A.lab_of(cv2.resize(img, (shape[1], shape[0]), interpolation=cv2.INTER_AREA))
    mc = cv2.resize(mask.astype(np.uint8), (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST) > 0
    mids = np.array([(a_ + b_) / 2 for _, a_, b_ in pieces]) * P
    mi = (np.clip(mids[:, 1].astype(int), 0, shape[0] - 1), np.clip(mids[:, 0].astype(int), 0, shape[1] - 1))
    st = {}

    def setup():
        """Sewing order = thread index, dark -> light (the simulator composites in index order)."""
        # line-only threads first: their root-to-root connectors hide under every L0 thread, while the carved
        # corridor keeps the lines themselves on top
        labs.sort(key=lambda c: ((id(c) in line_only) == bool(LINES_LAST), c[0]))  # line-only threads last: whiskers on top
        st["rgbs"], st["C"] = thread_labs(labs)
        st["cand"] = candidates(T, Tw, st["C"], [i for i, c in enumerate(labs) if id(c) in line_only | feat_only])
        st["idx"] = {id(c): i for i, c in enumerate(labs)}

    l1 = []  # correction strokes [(thread, needle points)]

    def simulate(col):
        per = LY.runs_of(pieces, col)
        comp_log = pull_comp(per, mask, s, abut_flags(pieces, col), carve)
        allp = {k: list(v) for k, v in per.items()}
        for k, p in l1:
            allp.setdefault(k, []).append(p)
        for ref, p, _ in l2:
            allp.setdefault(st["idx"][id(ref)], []).append(p)
        cv = ST.Canvas(photo, mc, st["C"], cap=2)
        cv.photo = photo
        seed_canvas(cv, allp)
        return cv, per, comp_log

    setup()
    col = assign(pieces, T, st["cand"], st["C"], theta, s, log, merge=False)  # pilot
    cv, per, comp_log = simulate(col)
    log(f"L0 on canvas: internal dE {cv.de_mean():.2f}, mean dLab {cv.r1[mc].mean(0).round(1)}")
    redo = False
    # a line thread the (unmerged) pilot barely uses (whisker white) becomes line-only: sewn first, out of L0's candidates
    l0mm = np.bincount(col, weights=[np.linalg.norm(b_ - a_) for _, a_, b_ in pieces], minlength=len(labs))
    for ref, _ in lines:
        if id(ref) not in line_only and l0mm[st["idx"][id(ref)]] < LINE_ONLY * l0mm.sum():
            line_only.add(id(ref))
            redo = True
    if GROW:  # photo colours no thread mix reaches after the L0 pilot (a green iris, a pink nose) become threads
        new = ST.grow_palette(cv, photo, log, max_total=12)
        labs += new
        redo |= bool(new)
    if redo:
        setup()
    C = st["C"]
    for it in range(PRECOMP):  # overlap of later strands biases the blend: aim the diffusion past the simulated miss
        # (the pilot's residual still holds after a palette change: the bias comes from strand overlap, not the palette)
        col = assign(pieces, T - PRECOMP_W * cv.r1[mi], st["cand"], C, theta, s, log)
        cv, per, comp_log = simulate(col)
        log(f"pre-compensation {it + 1}: internal dE {cv.de_mean():.2f}, mean dLab {cv.r1[mc].mean(0).round(1)}")
    c2i, s2i = np.cos(2 * theta).astype(np.float32), np.sin(2 * theta).astype(np.float32)
    rs = lambda a: cv2.resize(a, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)
    fine = (rs(c2i), rs(s2i))
    fields = dict(fine=fine, smooth=(cv2.GaussianBlur(fine[0], (0, 0), 3.0 * P), cv2.GaussianBlur(fine[1], (0, 0), 3.0 * P)))

    if L1_ON:  # correction strokes where the simulated render still misses the photo (edges, features)
        strokes = []
        passes = [dict(ST.PASSES[1], seed_err=L1_ERR, rounds=1), dict(ST.PASSES[2], seed_err=max(L1_ERR, ST.DETAIL_ERR))]
        foot = np.zeros(cv.tot.shape, np.uint8)  # L1 must not paint over the details (they lie in early blocks)
        for _, p, _ in l2:
            cv2.polylines(foot, [np.round(p * P * 16).astype(np.int32).reshape(-1, 1, 2)], False, 1, ST.TH + 2, cv2.LINE_8, shift=4)
        cv.tot[foot > 0] = 200
        ST.place(cv, fields, rng, log, strokes, island=ST.ISLAND, passes=passes)
        ST.prune(cv, strokes, ST.ISLAND, log)
        l1[:] = [(k, LY.push_ends(p, *(2 * [comp_mm(0.4 * float(G.arclen(p)[-1]))]))) for k, p, _ in strokes]
        log(f"L1: {len(l1)} strokes, {sum(float(G.arclen(p)[-1]) for _, p in l1):.0f} mm")

    def all_pieces(per):
        """Pieces per thread: L0 runs, then L1 strokes, then L2 details; tags; owner (kind, index) per piece."""
        po, to, ow = {}, {}, {}
        for k, v in per.items():
            for j, p in enumerate(v):
                po.setdefault(k, []).append(G.inside_design(p)), to.setdefault(k, []).append("fur"), ow.setdefault(k, []).append(("l0", j))
        for i, (k, p) in enumerate(l1):
            po.setdefault(k, []).append(G.inside_design(p)), to.setdefault(k, []).append("fur"), ow.setdefault(k, []).append(("l1", i))
        for i, (ref, p, tg) in enumerate(l2):
            k = st["idx"][id(ref)]
            po.setdefault(k, []).append(p), to.setdefault(k, []).append(tg), ow.setdefault(k, []).append(("l2", i))
        return po, to, ow

    cache = None
    for rd in range(ISLAND_ROUNDS + 1):
        pieces_of, tags_of, owner = all_pieces(per)
        blocks, rstats, groups, cache = route(cv, pieces_of, fields, None, log, tags_of, cache)
        if rd == ISLAND_ROUNDS:
            break
        # a run of pieces the router could only reach by a trim, holding < ISLAND_MM of thread: its L0 runs take a
        # neighbouring shade, its L1 strokes are dropped (the router itself judges reachability; island proxies never
        # matched it)
        ridx = {}
        for r in LY.run_index(pieces, col):
            ridx.setdefault(int(col[r[0]]), []).append(r)
        moved, drop, drop2 = 0, set(), set()
        for k, gs in groups.items():
            mm = [sum(float(G.arclen(pieces_of[k][j])[-1]) for j in g if j >= 0) for g in gs]
            if len(gs) > 1:
                log(f"  thread {k} run groups mm:", [round(x) for x in mm])
            big = int(np.argmax(mm))
            for gi, g in enumerate(gs):
                if gi == big or mm[gi] >= ISLAND_MM:
                    continue
                if mm[gi] < SPECK_MM and all(owner[k][j][0] == "l2" for j in g if j >= 0):
                    drop2 |= {owner[k][j][1] for j in g if j >= 0}  # an isolated speck of detail is not worth a trim
                for j in g:
                    kind, i = owner[k][j] if j >= 0 else ("", 0)
                    if kind == "l0":
                        moved += recolour(pieces, col, T, st["cand"], C, ridx[k][i], k)
                    elif kind == "l1":
                        drop.add(i)
        for k in range(len(labs)):  # a thread with < MIN_COLOUR_MM and no detail is not worth a colour change
            mm_k = sum(float(G.arclen(p)[-1]) for p in pieces_of.get(k, []))
            if 0 < mm_k < MIN_COLOUR_MM and not any(st["idx"][id(ref)] == k for ref, _, _ in l2):
                for r in ridx.get(k, []):
                    moved += recolour(pieces, col, T, st["cand"], C, r, k)
                drop |= {i for i, (k1, _) in enumerate(l1) if k1 == k}
        for k in range(len(labs)):  # a detail-only thread with < 40 mm (one small blob) takes its nearest thread
            mm_k = sum(float(G.arclen(p)[-1]) for p in pieces_of.get(k, []))
            if 0 < mm_k < 40 and not (col == k).any() and not any(k == k1 for k1, _ in l1) and \
                    not any(st["idx"][id(ref)] == k for ref, _ in lines):
                other = [c for c in labs if c is not labs[k]]
                near = min(other, key=lambda c: A.de76(c, labs[k]))
                l2[:] = [(near if ref is labs[k] else ref, p, tg) for ref, p, tg in l2]
                moved += 1
        l1[:] = [x for i, x in enumerate(l1) if i not in drop]
        l2[:] = [x for i, x in enumerate(l2) if i not in drop2]
        log(f"island round {rd + 1}: {moved} runs recoloured, {len(drop)} L1 strokes and {len(drop2)} detail specks dropped")
        if not moved and not drop and not drop2:
            break
        cv, per, comp_log = simulate(col)
    if any(cache[k].get("hit") for k in cache):  # a cached route saw other threads' old runs (hide / cover)
        pieces_of, tags_of, owner = all_pieces(per)
        blocks, rstats, groups, cache = route(cv, pieces_of, fields, None, log, tags_of, None)
    log("routing:", rstats)
    rgbs = st["rgbs"]
    threads = [sc.Thread(rgb, f"c{i + 1}") for i, rgb in enumerate(rgbs)]
    design = G.emit(blocks, W, H, threads)
    cc = [c.color for c in design.cmds if c.op == sc.COLOR_CHANGE]
    assert len(cc) == len(set(cc)), f"a colour is sewn in more than one block: {cc}"

    m = sc.metrics(design)
    mk10 = cv2.resize(mask.astype(np.uint8), (int(W * G.PPM) + 1, int(H * G.PPM) + 1), interpolation=cv2.INTER_NEAREST) > 0
    m.update(G.extra_metrics(list(sc.segments(design)), H, W, theta, s, mk10))
    m["stack_p99_breakdown"] = LY.stack_parts(design)
    m["connective_visibility"] = connective_visibility(design, rgbs)
    lt = {}
    for x0, y0, x1, y1, _, tag, _ in sc.segments(design):
        L = math.hypot(x1 - x0, y1 - y0)
        e = lt.setdefault(tag, [0, 0, 0])
        e[0] += 1
        e[1] += 1e-6 < L < 1.0
        e[2] += L > 5.0
    m["stitches_by_tag_n_under1_over5"] = lt
    m.update(palette=dict(k=K, extra=extra, unmixable=added, threads=[dict(name=t.name, rgb="#%02X%02X%02X" % t.rgb) for t in threads]),
             pull_compensation=[dict(thread=f"c{k + 1}", **{a: round(b, 3) if isinstance(b, float) else b for a, b in v.items()})
                                for k, v in sorted(comp_log.items())],
             routing=rstats, internal_de=round(cv.de_mean(), 2),
             colour_bias_dE=round(float(np.linalg.norm(cv.r1[mc].mean(0))), 2), mask=dict(minfo, refined_frac=round(float(mask.mean()), 3)))
    if guide_info is not None:
        m["learned_guide"] = guide_info
    return design, m


def write_photo(design, m, img, args, t0):
    assert m["too_long"] == 0, m["too_long"]
    m["runtime_s"] = round(time.time() - t0, 1)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    if os.environ.get("DBG_RENDER"):  # visible connectors red, hidden travel magenta
        dd = sc.Design(design.width_mm, design.height_mm, design.threads + [sc.Thread((255, 0, 0))],
                       [sc.Cmd(c.x, c.y, c.op, len(design.threads) if c.tag in ("connector", "hop") else c.color, c.tag) for c in design.cmds])
        sc.render(dd, args.out + "_conn.png", debug=True)
    if os.environ.get("DUMP"):  # experiments: tagged segments for offline analysis
        import pickle
        pickle.dump(list(sc.segments(design)), open(args.out + "_segs.pkl", "wb"))
    out = args.out
    sc.render(design, out + "_render.png")
    sc.write_emb_svg(design, out + ".emb.svg", name=os.path.basename(out))
    rend = cv2.imread(out + "_render.png")
    cv2.imwrite(out + "_compare.png", np.hstack([cv2.resize(img, (rend.shape[1], rend.shape[0]), interpolation=cv2.INTER_AREA), rend]))
    json.dump(m, open(out + "_metrics.json", "w"), indent=1, default=str)
    print(json.dumps({k: v for k, v in m.items() if k not in ("pull_compensation", "mask")}, indent=1, default=str))


if __name__ == "__main__":
    main()
