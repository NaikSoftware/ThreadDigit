#!/usr/bin/env python3
"""Flow-Conforming Boustrophedon Wavefront Thread Painting (FATP v6) — invented embroidery generator.

CLI (same as base/generate.py):
    python gen.py samples/X.jpg --width-mm 120 --out <prefix>

Writes:
    <prefix>.emb.svg
    <prefix>_metrics.json
    <prefix>_render.png

Core algorithm (photos / gradients):
  1. Adaptive gamut-aware Lab palette (k-means + asymmetric dark/bright gamut anchors + vivid detail hues).
  2. Strict <= 2-thread optical mixing decomposition at 5 px/mm (bounds visible thread stack to <= 2.0
     layers everywhere, eliminates posterisation) + gentle top-layer speck consolidation.
  3. Dark-to-light sewing order + exact alpha-compositing inversion + closed-loop canvas feedback
     on final-layer pixels (heals coverage gaps and raster bias automatically).
  4. Multi-scale coherent direction field (fine texture tangents + smooth contour flow + subtle
     layer cross-blend angle on low-coherence shading).
  5. Flow-Conforming Boustrophedon Wavefront Ribbons (ZERO internal strand doubling!):
       - Traces density-adaptive streamlines (local pitch d* = w_eff / alpha) and marches sideways
         at each turnaround tip with bounded forward overhang so consecutive parallel strands snake
         back-and-forth into long continuous zero-doubling ribbons (stack = 1 per layer!).
       - Random long-short phase staggering (2.0-4.4 mm stitches) + jittered alpha stop thresholds
         produce hand-painted feathered transitions + area-scaled pull compensation.
  6. Endpoint ribbon chaining + 2-opt ordering + stack-aware reverse-order hidden travel +
     invisible same-colour own-ribbon travel + flow-aligned support connectors + crisp corner-pinned
     bean ridge lines sewn last.

Flat art / geometric shapes (synthetic images):
  Crisp tatami / satin_column / concentric / corner-pinned bean pipeline imported from base/.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time

import cv2
import numpy as np
from scipy import ndimage as ndi
from scipy.spatial import cKDTree
from skimage.graph import route_through_array

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "base"))

import analysis as A  # noqa: E402
import generate as G  # noqa: E402
import stitchcore as sc  # noqa: E402

PPM = 10.0
THREAD_PX = 4
GRID_PPM = 5.0  # 0.2 mm working grid
TRAVEL_MAX = 2.5
FUR_MAX = 6.5


# --- Helpers -----------------------------------------------------------------

def comp_mm(area_mm2: float) -> float:
    return float(np.clip(0.1 + 0.015 * math.sqrt(max(0.0, area_mm2)), 0.1, 0.6))


def bean_pinned(p: np.ndarray, passes: int = 3) -> np.ndarray:
    """Bean stitch along polyline p with sharp corners preserved as exact needle points."""
    if len(p) < 2:
        return p
    segs = []
    cur = [p[0]]
    for i in range(1, len(p) - 1):
        cur.append(p[i])
        v1 = p[i] - p[i - 1]
        v2 = p[i + 1] - p[i]
        n1, n2 = float(np.linalg.norm(v1)), float(np.linalg.norm(v2))
        if n1 > 1e-6 and n2 > 1e-6 and float(np.dot(v1, v2)) / (n1 * n2) < math.cos(math.radians(25)):
            segs.append(np.array(cur))
            cur = [p[i]]
    cur.append(p[-1])
    segs.append(np.array(cur))

    q_pts = [segs[0][0]]
    for seg in segs:
        cum = G.arclen(seg)
        L = float(cum[-1])
        if L < 0.5:
            if np.linalg.norm(seg[-1] - q_pts[-1]) >= 0.5:
                q_pts.append(seg[-1])
            continue
        n = max(1, int(math.ceil(L / 2.6)))
        sub = G.at(seg, cum, np.linspace(0, L, n + 1))
        for pt in sub[1:]:
            if np.linalg.norm(pt - q_pts[-1]) >= 0.6:
                q_pts.append(pt)
        if np.linalg.norm(seg[-1] - q_pts[-1]) > 1e-4:
            if len(q_pts) > 1 and np.linalg.norm(seg[-1] - q_pts[-2]) >= 0.6:
                q_pts[-1] = seg[-1]
            else:
                q_pts.append(seg[-1])
    q = np.array(q_pts)
    if len(q) < 2:
        return q
    out = [q[0]]
    for a, b in zip(q[:-1], q[1:]):
        out += [b, a, b] if passes >= 3 else [b]
    if passes == 4:
        out += list(q[-2::-1])
    return np.array(out)


# --- 1. Adaptive Gamut-Aware Palette -----------------------------------------

def find_detail_colours(lab_img: np.ndarray, px_mask: np.ndarray, cen: list, s: float,
                        max_total: int, far_de: float = 12.0, min_sep: float = 14.0, cap: int = 2) -> int:
    """Compact high-contrast detail hues (irises, lips, pink nose, bindi) missed by global k-means."""
    blur = cv2.GaussianBlur(lab_img, (0, 0), max(0.7, 0.12 / s))
    C = np.array(cen, np.float32)
    far = (np.min(np.linalg.norm(blur[:, :, None, :] - C[None, None], axis=-1), axis=2) > far_de) & px_mask
    n, cl, st, _ = cv2.connectedComponentsWithStats(far.astype(np.uint8), connectivity=8)
    r = max(2, int(round(1.0 / s)))
    cand = []
    for i in range(1, n):
        a = st[i, cv2.CC_STAT_AREA] * s * s
        if a < 1.5 or a > 65.0:
            continue
        x0, y0, bw, bh = st[i, :4]
        X0, Y0 = max(0, x0 - r), max(0, y0 - r)
        X1, Y1 = min(cl.shape[1], x0 + bw + r), min(cl.shape[0], y0 + bh + r)
        cm = (cl[Y0:Y1, X0:X1] == i).astype(np.uint8)
        ring = (cv2.dilate(cm, np.ones((2 * r + 1, 2 * r + 1), np.uint8)) > 0) & (cm == 0) & px_mask[Y0:Y1, X0:X1]
        if ring.sum() < 5:
            continue
        sub = lab_img[Y0:Y1, X0:X1]
        c = sub[cm > 0].mean(0)
        rc = sub[ring].mean(0)
        d_ring = float(A.de76(c, rc))
        d_ab = float(math.hypot(c[1] - rc[1], c[2] - rc[2]))
        if d_ring >= 25.0 or (d_ring >= 15.0 and d_ab >= 13.5):
            cand.append(((d_ring + 0.8 * d_ab) * math.sqrt(a), c))
    added = 0
    for _, c in sorted(cand, key=lambda t: -t[0]):
        if added >= cap or len(cen) >= max_total:
            break
        if float(np.min(A.de76(c, np.array(cen, np.float32)))) >= min_sep:
            cen.append(c.tolist())
            added += 1
    return added


def smart_palette(lab_img: np.ndarray, px_mask: np.ndarray, s: float, seed: int = 7, max_total: int = 11):
    """Adaptive Lab palette with gamut anchors (dark 1.5%, bright 1.5%) + outlier/detail hues."""
    pts = lab_img[px_mask].reshape(-1, 3)
    rng = np.random.default_rng(seed)
    sub = pts[rng.choice(len(pts), min(len(pts), 60000), replace=False)].astype(np.float32)
    table, chosen, prev = [], None, None
    for k in range(3, 10):
        cen, err = A._km(sub, k, seed)
        table.append((k, round(err, 2)))
        if k > 4 and prev is not None and err <= 7.5 and err > 0.942 * prev[2]:
            chosen = prev[:2]
            break
        if k >= 4 and err <= 5.2:
            chosen = (k, cen)
            break
        prev = (k, cen, err)
    if chosen is None:
        chosen = (9, cen)
    K_base = chosen[0]
    cen = [c for c in chosen[1].tolist()]

    blur = cv2.GaussianBlur(lab_img, (0, 0), max(1.0, 0.3 / s))
    bpts = blur[px_mask]
    extra = 0
    # Dark 1.5% anchor (sewn first -> 0 trims, crisp darks)
    d_thr = float(np.quantile(bpts[:, 0], 0.015))
    dsel = bpts[bpts[:, 0] <= d_thr]
    if len(dsel) >= 30:
        c = dsel.mean(0)
        if len(cen) < max_total and float(np.min(A.de76(c, np.array(cen, np.float32)))) > 10.5:
            cen.append(c.tolist())
            extra += 1
    # Bright 1.5% anchor (catches bright cat muzzle, macaw white cheek, strong highlights)
    b_thr = float(np.quantile(bpts[:, 0], 0.985))
    bsel = bpts[bpts[:, 0] >= b_thr]
    if len(bsel) >= 30:
        c = bsel.mean(0)
        if len(cen) < max_total and float(np.min(A.de76(c, np.array(cen, np.float32)))) > 12.0:
            cen.append(c.tolist())
            extra += 1

    far = sub[np.min(A.de76(sub[:, None, :], np.array(cen, np.float32)[None]), axis=1) > 13.5]
    if len(far) >= max(35, 0.003 * len(sub)):
        for k in range(1, 3):
            ec, err = A._km(far, k, seed) if len(far) > k else (far[:1], 0.0)
            if err <= 8.5 or k == 2:
                break
        for c in ec.tolist():
            if len(cen) < max_total and float(np.min(A.de76(c, np.array(cen, np.float32)))) > 13.0:
                cen.append(c)
                extra += 1

    extra += find_detail_colours(lab_img, px_mask, cen, s, max_total)

    cen = sorted(cen, key=lambda c: c[0])
    merged = []
    for c in cen:
        j = int(np.argmin(A.de76(c, np.array(merged, np.float32)))) if merged else -1
        if merged and float(A.de76(c, merged[j])) < 6.0:
            merged[j] = ((np.array(merged[j]) + np.array(c)) / 2.0).tolist()
        else:
            merged.append(c)
    return merged, table, K_base, extra


# --- 2. Multi-Scale Direction Field on 5 px/mm Grid --------------------------

def multiscale_flow(img_5: np.ndarray, mask_5: np.ndarray, gs: float):
    """Blend fine-scale structure tensor with smooth contour flow on the 5 px/mm working grid."""
    gray = cv2.cvtColor(img_5, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)

    def tensor(sig_mm):
        sig = max(1.2, sig_mm / gs)
        jxx = cv2.GaussianBlur(gx * gx, (0, 0), sig)
        jxy = cv2.GaussianBlur(gx * gy, (0, 0), sig)
        jyy = cv2.GaussianBlur(gy * gy, (0, 0), sig)
        th = 0.5 * np.arctan2(2 * jxy, jxx - jyy) + np.pi / 2
        coh = np.sqrt((jxx - jyy) ** 2 + 4 * jxy ** 2) / (jxx + jyy + 1e-8)
        return th, coh

    th_f, coh_f = tensor(0.8)
    th_c, coh_c = tensor(1.8)

    wgt = ((coh_c ** 2) * mask_5.astype(np.float32)).astype(np.float32)
    c2c, s2c = np.cos(2 * th_c).astype(np.float32), np.sin(2 * th_c).astype(np.float32)
    G4 = lambda a: cv2.GaussianBlur(a, (0, 0), 4.5 / gs)
    gw = G4(wgt) + 1e-6
    pc, ps = G4(wgt * c2c) / gw, G4(wgt * s2c) / gw

    w_c = np.clip((coh_c - 0.15) / 0.35, 0.0, 1.0)
    c2_sm = cv2.GaussianBlur((w_c * c2c + (1.0 - w_c) * pc).astype(np.float32), (0, 0), 1.6 / gs)
    s2_sm = cv2.GaussianBlur((w_c * s2c + (1.0 - w_c) * ps).astype(np.float32), (0, 0), 1.6 / gs)
    th_sm = 0.5 * np.arctan2(s2_sm, c2_sm)

    w_f = np.clip((coh_f - 0.25) / 0.35, 0.0, 1.0)
    c2 = w_f * np.cos(2 * th_f) + (1.0 - w_f) * np.cos(2 * th_sm)
    s2 = w_f * np.sin(2 * th_f) + (1.0 - w_f) * np.sin(2 * th_sm)
    c2 = cv2.GaussianBlur(c2.astype(np.float32), (0, 0), 0.7 / gs)
    s2 = cv2.GaussianBlur(s2.astype(np.float32), (0, 0), 0.7 / gs)
    th_blend = 0.5 * np.arctan2(s2, c2)
    return th_blend.astype(np.float32), th_sm.astype(np.float32), coh_f.astype(np.float32)


# --- 3. Strict <= 2-Thread Optical Mixing Decomposition ----------------------

def decompose_2thread(I_lab: np.ndarray, C_lab: np.ndarray, mask5: np.ndarray, gs: float,
                      max_span: float = 52.0, span_pen: float = 0.04, snap: float = 0.14):
    """Sparse convex mix of STRICTLY <= 2 nearby palette threads per pixel!"""
    K = len(C_lab)
    gh, gw = I_lab.shape[:2]
    best_err = np.full((gh, gw), 1e9, np.float32)
    best_a = np.zeros((gh, gw), np.int16)
    best_b = np.zeros((gh, gw), np.int16)
    best_t = np.zeros((gh, gw), np.float32)

    for a in range(K):
        err = np.linalg.norm(I_lab - C_lab[a], axis=2)
        m = err < best_err
        best_err[m] = err[m]
        best_a[m] = a
        best_b[m] = a
        best_t[m] = 0.0

    for a in range(K):
        for b in range(a + 1, K):
            v = C_lab[b] - C_lab[a]
            span = float(np.linalg.norm(v))
            if span < 1e-3 or span > max_span:
                continue
            v2 = span * span
            t = np.clip(np.sum((I_lab - C_lab[a]) * v, axis=2) / v2, 0.0, 1.0)
            t = np.where(t < snap, 0.0, np.where(t > 1.0 - snap, 1.0, t))
            mix = C_lab[a] + t[..., None] * v
            err = np.linalg.norm(I_lab - mix, axis=2) + span_pen * span * t * (1.0 - t)
            m = err < best_err
            best_err[m] = err[m]
            best_a[m] = a
            best_b[m] = b
            best_t[m] = t[m]

    W = np.zeros((K, gh, gw), np.float32)
    ys, xs = np.nonzero(mask5)
    ba, bb, bt = best_a[ys, xs], best_b[ys, xs], best_t[ys, xs]
    np.add.at(W, (ba, ys, xs), 1.0 - bt)
    np.add.at(W, (bb, ys, xs), bt)

    mf = mask5.astype(np.float32)
    den = np.maximum(cv2.GaussianBlur(mf, (0, 0), 1.0), 1e-6)
    for k in range(K):
        W[k] = cv2.GaussianBlur(W[k] * mf, (0, 0), 1.0) / den * mf

    # Strict top-2 sparsity per pixel -> total layer stack <= 2.0 everywhere
    if K > 2:
        part = np.argpartition(W, K - 2, axis=0)
        keep_mask = np.zeros_like(W, dtype=bool)
        yy, xx = np.mgrid[0:gh, 0:gw]
        keep_mask[part[K - 1], yy, xx] = True
        keep_mask[part[K - 2], yy, xx] = True
        W = np.where(keep_mask, W, 0.0)
    W[W < 0.13] = 0.0

    # Gentle speck cleanup on tiny low-contrast isolated flecks (stronger on last 2 layers)
    k_br = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))  # 3.4 mm
    for k in range(K):
        sup = (W[k] >= 0.13) & mask5
        if not sup.any():
            continue
        closed = cv2.morphologyEx(sup.astype(np.uint8), cv2.MORPH_CLOSE, k_br) > 0
        n, cl, _, _ = cv2.connectedComponentsWithStats(closed.astype(np.uint8), connectivity=8)
        late_frac = k / max(1, K - 1)
        min_low_a = 3.5 + 11.0 * (late_frac ** 2)
        drop = np.zeros((gh, gw), bool)
        for i in range(1, n):
            sel = (cl == i) & sup
            if not sel.any():
                continue
            a_mm2 = float(sel.sum()) * gs * gs
            if a_mm2 >= min_low_a:
                continue
            mean_c = I_lab[sel].mean(0)
            other_d = min(float(np.linalg.norm(mean_c - C_lab[j]))
                          for j in range(K) if j != k) if K > 1 else 0.0
            max_w = float(W[k][sel].max())
            if other_d >= 21.0 and a_mm2 >= 0.9:
                continue
            if a_mm2 < 2.5 or (max_w < 0.65 and other_d < 17.5) or (late_frac > 0.72 and other_d < 16.5):
                drop |= sel
        if drop.any():
            W[k][drop] = 0.0

    wsum = W.sum(axis=0)
    empty = mask5 & (wsum < 1e-5)
    if empty.any():
        ey, ex = np.nonzero(empty)
        d_all = np.linalg.norm(I_lab[ey, ex][:, None, :] - C_lab[None, :, :], axis=-1)
        nearest = np.argmin(d_all, axis=1)
        W[nearest, ey, ex] = 1.0
        wsum = W.sum(axis=0)
    W = np.where(mask5[None], W / np.maximum(wsum[None], 1e-6), 0.0)
    return W


# --- 4. Flow-Conforming Boustrophedon Wavefront Ribbons (FIXED overhang!) ----

def strand_to_stitches(p: np.ndarray, comp: float, mask5: np.ndarray, gs: float,
                       rng: np.random.Generator, lo: float = 2.0, hi: float = 4.4) -> np.ndarray:
    """Bounded pull compensation + staggered long-and-short running stitches."""
    cum = G.arclen(p)
    L = float(cum[-1])
    c = min(comp, 0.25 * L)
    gh, gw = mask5.shape
    if c > 0.05 and len(p) >= 2:
        d0 = p[0] - p[min(2, len(p) - 1)]
        d1 = p[-1] - p[max(0, len(p) - 3)]
        d0 /= float(np.linalg.norm(d0)) + 1e-9
        d1 /= float(np.linalg.norm(d1)) + 1e-9
        p0_ext = p[0] + d0 * c
        p1_ext = p[-1] + d1 * c
        parts = []
        px0, py0 = int(p0_ext[0] / gs), int(p0_ext[1] / gs)
        if 0 <= px0 < gw and 0 <= py0 < gh:
            parts.append(p0_ext[None])
        parts.append(p)
        px1, py1 = int(p1_ext[0] / gs), int(p1_ext[1] / gs)
        if 0 <= px1 < gw and 0 <= py1 < gh:
            parts.append(p1_ext[None])
        p = np.vstack(parts)
    L2 = float(G.arclen(p)[-1])
    lo_s, hi_s = (1.1, 2.3) if L2 < 3.0 else (lo, hi)
    return G.run_stitches(p, rng, lo_s, hi_s, phase=True)


def wavefront_ribbons(alpha: np.ndarray, mask5: np.ndarray, theta: np.ndarray,
                      gs: float, rng: np.random.Generator,
                      w_eff: float = 0.36, min_alpha: float = 0.13,
                      min_len: float = 1.3, max_len: float = 40.0,
                      step: float = 0.35, jitter_deg: float = 3.5):
    """Flow-Conforming Boustrophedon Wavefront generator (ZERO internal strand doubling!):
    When stepping sideways from cur_end to cand, clips the forward overhang of the new strand
    to <= 1.2 mm so the new strand ALWAYS starts right next to cur_end and sweeps back parallel
    to the previous strand — growing long 15-40 strand serpentine ribbons with stack = 1!"""
    gh, gw = alpha.shape
    active = mask5 & (alpha >= min_alpha * 0.7)
    if not active.any():
        return [], []

    # Calibrated pitch: tight 0.36 mm on solid cores (zero bare-fabric slits), calibrated 0.54/alpha on
    # translucent shading (accounts for 0.40 mm thread + turnaround hops + cross-overlap -> zero +L bias!)
    w_map = np.where(alpha >= 0.82, w_eff, 0.54).astype(np.float32)
    d_map = np.clip(w_map / np.clip(alpha, min_alpha, 1.0), w_eff, 2.6)
    CELL = 1.3
    grid: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    cnt = np.zeros((gh, gw), np.uint8)
    tpx = max(1, int(round(0.36 / gs)))

    n_cc, cl_cc, st_cc, _ = cv2.connectedComponentsWithStats((alpha >= min_alpha).astype(np.uint8), connectivity=8)

    def mark(p: np.ndarray):
        q = (p / gs).astype(np.int32)
        x0_, y0_ = np.maximum(q.min(0) - tpx, 0)
        x1_, y1_ = np.minimum(q.max(0) + tpx + 1, [gw, gh])
        if x1_ > x0_ and y1_ > y0_:
            m = np.zeros((y1_ - y0_, x1_ - x0_), np.uint8)
            cv2.polylines(m, [(q - [x0_, y0_]).reshape(-1, 1, 2)], False, 1, tpx)
            cnt[y0_:y1_, x0_:x1_] = np.minimum(cnt[y0_:y1_, x0_:x1_] + m, 250)
        for qx, qy in p[::2]:
            qpx = min(gw - 1, max(0, int(qx / gs)))
            qpy = min(gh - 1, max(0, int(qy / gs)))
            grid.setdefault((int(qx / CELL), int(qy / CELL)), []).append((qx, qy, float(d_map[qpy, qpx])))
        for qx, qy in (p[0], p[-1]):
            qpx = min(gw - 1, max(0, int(qx / gs)))
            qpy = min(gh - 1, max(0, int(qy / gs)))
            grid.setdefault((int(qx / CELL), int(qy / CELL)), []).append((qx, qy, float(d_map[qpy, qpx])))

    def near(x: float, y: float, d_loc: float, gamma: float) -> bool:
        ci, cj = int(x / CELL), int(y / CELL)
        rad_cells = 1 if d_loc * gamma < CELL * 0.95 else 2
        for a in range(ci - rad_cells, ci + rad_cells + 1):
            for b in range(cj - rad_cells, cj + rad_cells + 1):
                pts = grid.get((a, b))
                if not pts:
                    continue
                for qx, qy, qd in pts:
                    r = gamma * 0.5 * (d_loc + qd)
                    dx, dy = x - qx, y - qy
                    if dx * dx + dy * dy < r * r:
                        return True
        return False

    def ok_px(x: float, y: float):
        px, py = int(x / gs), int(y / gs)
        if 0 <= px < gw and 0 <= py < gh and mask5[py, px]:
            return px, py
        return None

    def direc(px: int, py: int, prev: tuple[float, float], jit: float):
        a = float(theta[py, px]) + jit
        dx, dy = math.cos(a), math.sin(a)
        return (dx, dy) if dx * prev[0] + dy * prev[1] >= 0 else (-dx, -dy)

    max_steps_full = int(max_len / step)
    max_steps_half = max_steps_full // 2

    def trace_from(x: float, y: float, gamma_s: float, gamma_t: float, mlen: float,
                   pref_dir: tuple[float, float] | None = None, back_steps: int | None = None):
        """If pref_dir is given, integrates primarily along pref_dir (full length) and at most
        `back_steps` opposite to pref_dir so p[0] stays right next to the turnaround tip!"""
        pxy = ok_px(x, y)
        if pxy is None:
            return None
        px, py = pxy
        if alpha[py, px] < min_alpha:
            return None
        # For translucent shading, require stricter separation so actual covered area matches alpha!
        is_shade = alpha[py, px] < 0.82
        gs_eff = max(gamma_s, 0.88) if is_shade else gamma_s
        gt_eff = max(gamma_t, 0.72) if is_shade else gamma_t
        d_loc = float(d_map[py, px])
        if near(x, y, d_loc, gs_eff):
            return None
        jit = math.radians(float(rng.uniform(-jitter_deg, jitter_deg)))
        a_stop = float(rng.uniform(0.10, 0.22))
        a0 = float(theta[py, px]) + jit
        d0 = (math.cos(a0), math.sin(a0))
        if pref_dir is not None and (d0[0] * pref_dir[0] + d0[1] * pref_dir[1]) < 0:
            d0 = (-d0[0], -d0[1])

        def integrate(d_init, max_st):
            pts = []
            cx, cy, cd = x, y, d_init
            for _ in range(max_st):
                cxy = ok_px(cx, cy)
                if cxy is None:
                    break
                d1 = direc(cxy[0], cxy[1], cd, jit)
                mx, my = cx + d1[0] * step * 0.5, cy + d1[1] * step * 0.5
                mxy = ok_px(mx, my)
                if mxy is None:
                    break
                d2 = direc(mxy[0], mxy[1], d1, jit)
                if d2[0] * cd[0] + d2[1] * cd[1] < 0.82:
                    break
                nx_, ny_ = cx + d2[0] * step, cy + d2[1] * step
                nxy = ok_px(nx_, ny_)
                if nxy is None:
                    break
                npx, npy = nxy
                if alpha[npy, npx] < a_stop or cnt[npy, npx] >= 2:
                    break
                gt_cur = max(gamma_t, 0.72) if alpha[npy, npx] < 0.82 else gamma_t
                if near(nx_, ny_, float(d_map[npy, npx]), gt_cur):
                    break
                pts.append((nx_, ny_))
                cx, cy, cd = nx_, ny_, d2
            return pts

        if pref_dir is not None:
            fwd = integrate(d0, max_steps_full)
            bwd = integrate((-d0[0], -d0[1]), back_steps if back_steps is not None else 3)
        else:
            fwd = integrate(d0, max_steps_half)
            bwd = integrate((-d0[0], -d0[1]), max_steps_half)
        p = np.array(bwd[::-1] + [(x, y)] + fwd, dtype=np.float64)
        if len(p) < 2 or float(G.arclen(p)[-1]) < mlen:
            return None
        return p

    def step_wavefront(first_strand: np.ndarray, side: float, gamma_s: float, gamma_t: float, mlen: float):
        """March sideways on `side`, alternating forward/backward with bounded turnaround overhang."""
        chain = []
        prev = first_strand
        cur_end = prev[-1]
        for _ in range(160):
            L_p = len(prev)
            found = None
            step_idx = max(1, L_p // 20)
            idxs = list(range(L_p - 1, -1, -step_idx))
            if idxs[-1] != 0:
                idxs.append(0)
            for idx in idxs:
                pt = prev[idx]
                if float(np.linalg.norm(pt - cur_end)) > 5.5:
                    break
                j0, j1 = max(0, idx - 1), min(L_p - 1, idx + 1)
                tv = prev[j1] - prev[j0]
                tn = float(np.linalg.norm(tv))
                if tn < 1e-6:
                    continue
                tx, ty = tv[0] / tn, tv[1] / tn
                nx_, ny_ = -ty, tx
                qpx = min(gw - 1, max(0, int(pt[0] / gs)))
                qpy = min(gh - 1, max(0, int(pt[1] / gs)))
                sep = float(d_map[qpy, qpx])
                p_new = None
                for mult in (1.05, 1.32):
                    cand_x = float(pt[0] + side * mult * sep * nx_)
                    cand_y = float(pt[1] + side * mult * sep * ny_)
                    p_new = trace_from(cand_x, cand_y, gamma_s, gamma_t, mlen,
                                       pref_dir=(-tx, -ty), back_steps=3)
                    if p_new is not None:
                        break
                if p_new is None:
                    continue
                d0 = float(np.linalg.norm(p_new[0] - cur_end))
                d1 = float(np.linalg.norm(p_new[-1] - cur_end))
                if d1 < d0:
                    p_new = p_new[::-1]
                    d0 = d1
                if d0 <= max(2.8, 2.2 * sep):
                    # Flip `side` sign whenever p_new runs opposite to prev so we keep marching outward!
                    v_prev = prev[-1] - prev[0]
                    v_new = p_new[-1] - p_new[0]
                    if float(np.dot(v_prev, v_new)) < 0:
                        side = -side
                    found = p_new
                    break
            if found is None:
                break
            mark(found)
            chain.append(found)
            prev = found
            cur_end = found[-1]
        return chain

    ribbons = []
    comp_entries = []
    logged_cc = set()

    def build_ribbon(raw_list: list[np.ndarray]):
        stitched = []
        for p in raw_list:
            mid = p[len(p) // 2]
            mpx = min(gw - 1, max(0, int(mid[0] / gs)))
            mpy = min(gh - 1, max(0, int(mid[1] / gs)))
            gid = int(cl_cc[mpy, mpx])
            a_cc = float(st_cc[gid, cv2.CC_STAT_AREA]) * gs * gs if gid > 0 else 4.0
            cp = comp_mm(a_cc)
            if gid > 0 and gid not in logged_cc and a_cc >= 2.0:
                logged_cc.add(gid)
                comp_entries.append((gid, a_cc, cp))
            # Full pull comp on solid regions; gentle bounded comp on interior translucent shading
            # so light shading tips don't smear +0.5 mm over dark stripes/eyes
            a_mid = float(alpha[mpy, mpx])
            cp_use = cp if a_mid >= 0.78 else min(cp, 0.15)
            sp = strand_to_stitches(p, cp_use, mask5, gs, rng, lo=2.0, hi=4.4)
            if len(sp) >= 2 and float(G.arclen(sp)[-1]) >= 0.85:
                stitched.append(sp)
        if not stitched:
            return None
        pts_list, tags_list = [], []
        for sp in stitched:
            if not pts_list:
                pts_list.extend(sp)
                tags_list.extend(["fur"] * len(sp))
            else:
                d_gap = float(np.linalg.norm(sp[0] - pts_list[-1]))
                if d_gap < 0.55:
                    pts_list.extend(sp[1:])
                    tags_list.extend(["fur"] * (len(sp) - 1))
                else:
                    pts_list.append(sp[0])
                    tags_list.append("hop")
                    pts_list.extend(sp[1:])
                    tags_list.extend(["fur"] * (len(sp) - 1))
        return dict(pts=G.inside_design(np.array(pts_list, dtype=np.float64)),
                    tags=tags_list, rev=True, n_strands=len(stitched))

    def run_pass(coords: np.ndarray, gamma_s: float, gamma_t: float, mlen: float):
        for x, y in coords:
            p0 = trace_from(float(x), float(y), gamma_s, gamma_t, mlen)
            if p0 is None:
                continue
            mark(p0)
            fwd_chain = step_wavefront(p0, +1.0, gamma_s, gamma_t, mlen)
            bwd_chain = step_wavefront(p0[::-1], +1.0, gamma_s, gamma_t, mlen)
            full = [q[::-1] for q in reversed(bwd_chain)] + [p0] + fwd_chain
            rb = build_ribbon(full)
            if rb is not None:
                ribbons.append(rb)

    ys, xs = np.nonzero(mask5 & (alpha >= min_alpha))
    sel = (ys % 2 == 0) & (xs % 2 == 0)
    ys, xs = ys[sel], xs[sel]
    if len(xs):
        vals = alpha[ys, xs] + rng.uniform(0, 0.12, len(xs))
        ord_idx = np.argsort(-vals)
        coords = np.stack([(xs[ord_idx] + 0.5) * gs, (ys[ord_idx] + 0.5) * gs], 1)
        run_pass(coords, gamma_s=0.78, gamma_t=0.56, mlen=min_len)

    # Tight gap-fill strictly on uncovered solid core (alpha >= 0.78) to eliminate bare-fabric slits
    solid = mask5 & (alpha >= 0.78)
    if solid.any():
        for _ in range(2):
            holes = solid & (cnt == 0)
            if holes.sum() < max(10, 0.008 * solid.sum()):
                break
            hy, hx = np.nonzero(holes)
            perm = rng.permutation(len(hx))[:max(1, len(hx) // 2)]
            coords = np.stack([(hx[perm] + 0.5) * gs, (hy[perm] + 0.5) * gs], 1)
            run_pass(coords, gamma_s=0.56, gamma_t=0.44, mlen=1.0)

    return ribbons, comp_entries


def chain_ribbons_zero_double(ribbons: list[dict], alpha: np.ndarray, mask5: np.ndarray,
                              theta: np.ndarray, gs: float, tone_ok5: np.ndarray,
                              max_link: float = 4.2) -> list[dict]:
    """Greedily chain ribbon endpoints into longer zero-doubling super-ribbons."""
    n = len(ribbons)
    if n <= 1:
        return ribbons
    gh, gw = alpha.shape
    E = np.zeros((2 * n, 2), np.float64)
    for k, r in enumerate(ribbons):
        E[2 * k] = r["pts"][0]
        E[2 * k + 1] = r["pts"][-1]

    pairs = cKDTree(E).query_pairs(max_link, output_type="ndarray")
    cands = []
    if len(pairs):
        i, j = pairs[:, 0], pairs[:, 1]
        keep = (i // 2) != (j // 2)
        i, j = i[keep], j[keep]
        if len(i):
            D = np.linalg.norm(E[i] - E[j], axis=1)
            M = 0.5 * (E[i] + E[j])
            mx = np.clip((M[:, 0] / gs).astype(int), 0, gw - 1)
            my = np.clip((M[:, 1] / gs).astype(int), 0, gh - 1)
            mk_ok = mask5[my, mx]
            ok_s = (D <= 2.0) | (alpha[my, mx] >= 0.03) | ((D <= 4.0) & tone_ok5[my, mx])
            valid = mk_ok & ok_s
            idx_v = np.nonzero(valid)[0]
            if len(idx_v):
                iv, jv, dv = i[idx_v], j[idx_v], D[idx_v]
                vvec = E[jv] - E[iv]
                mvx = np.clip((0.5 * (E[iv, 0] + E[jv, 0]) / gs).astype(int), 0, gw - 1)
                mvy = np.clip((0.5 * (E[iv, 1] + E[jv, 1]) / gs).astype(int), 0, gh - 1)
                sn2 = np.sin(np.arctan2(vvec[:, 1], vvec[:, 0]) - theta[mvy, mvx]) ** 2
                cost = np.where(dv <= 1.5, dv, dv * (1.0 + 3.0 * sn2))
                cands = [(int(iv[q]), int(jv[q])) for q in np.argsort(cost)]

    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    link = {}
    for e1, e2 in cands:
        if e1 in link or e2 in link:
            continue
        r1, r2 = find(e1 // 2), find(e2 // 2)
        if r1 == r2:
            continue
        parent[r1] = r2
        link[e1] = e2
        link[e2] = e1

    visited = [False] * n
    out = []
    for k in range(n):
        if visited[k]:
            continue
        start_e = (2 * k) if (2 * k) not in link else ((2 * k + 1) if (2 * k + 1) not in link else None)
        if start_e is None:
            continue
        pts_list, tags_list = [], []
        cur_e = start_e
        while True:
            rk = cur_e // 2
            visited[rk] = True
            R = ribbons[rk]
            p = R["pts"] if (cur_e % 2 == 0) else R["pts"][::-1]
            tg = R["tags"] if (cur_e % 2 == 0) else R["tags"][::-1]
            if not pts_list:
                pts_list.extend(p)
                tags_list.extend(tg)
            else:
                d_gap = float(np.linalg.norm(p[0] - pts_list[-1]))
                if d_gap < 0.55:
                    pts_list.extend(p[1:])
                    tags_list.extend(tg[1:])
                else:
                    pts_list.append(p[0])
                    tags_list.append("hop")
                    pts_list.extend(p[1:])
                    tags_list.extend(tg[1:])
            exit_e = cur_e ^ 1
            if exit_e not in link:
                break
            cur_e = link[exit_e]
        out.append(dict(pts=G.inside_design(np.array(pts_list, dtype=np.float64)),
                        tags=tags_list, rev=True))
    return out


def order_ribbons(ribbons: list[dict], start_pos: np.ndarray | None) -> list[dict]:
    """Greedy nearest-endpoint ordering (reversible) + 2-opt."""
    if not ribbons:
        return []
    rem = list(range(len(ribbons)))
    seq_idx = []
    pos = start_pos
    while rem:
        if pos is None:
            best_i, best_rev = rem[0], False
        else:
            best_d, best_i, best_rev = 1e18, rem[0], False
            for idx in rem:
                P = ribbons[idx]["pts"]
                ds = float(np.linalg.norm(P[0] - pos))
                de = float(np.linalg.norm(P[-1] - pos)) if ribbons[idx]["rev"] else 1e18
                if ds < best_d:
                    best_d, best_i, best_rev = ds, idx, False
                if de < best_d:
                    best_d, best_i, best_rev = de, idx, True
        rem.remove(best_i)
        seq_idx.append((best_i, best_rev))
        P = ribbons[best_i]["pts"]
        pos = P[0] if best_rev else P[-1]

    m = len(seq_idx)
    if 3 <= m <= 200:
        def end_pts(item):
            P = ribbons[item[0]]["pts"]
            return (P[-1], P[0]) if item[1] else (P[0], P[-1])

        improved = True
        iters = 0
        while improved and iters < 30:
            improved = False
            iters += 1
            for i in range(m - 2):
                _, a1 = end_pts(seq_idx[i])
                b0, _ = end_pts(seq_idx[i + 1])
                d_ab = float(np.linalg.norm(b0 - a1))
                for j in range(i + 2, m):
                    _, c1 = end_pts(seq_idx[j - 1])
                    d0, _ = end_pts(seq_idx[j])
                    new_d = float(np.linalg.norm(c1 - a1)) + float(np.linalg.norm(d0 - b0))
                    old_d = d_ab + float(np.linalg.norm(d0 - c1))
                    if new_d + 0.5 < old_d and all(ribbons[seq_idx[k][0]]["rev"] for k in range(i + 1, j)):
                        seq_idx[i + 1:j] = [(idx, not rv) for idx, rv in reversed(seq_idx[i + 1:j])]
                        improved = True
                        break
                if improved:
                    break

    out = []
    for idx, rv in seq_idx:
        r = ribbons[idx]
        if rv:
            out.append(dict(pts=r["pts"][::-1].copy(), tags=r["tags"][::-1], rev=r["rev"]))
        else:
            out.append(dict(pts=r["pts"].copy(), tags=list(r["tags"]), rev=r["rev"]))
    return out


# --- 5. Stack-Aware Reverse-Order Routing ------------------------------------

def route_path_grid(cost_grid: np.ndarray, a: np.ndarray, b: np.ndarray,
                    hide: np.ndarray, box_off: tuple[int, int], f: int) -> np.ndarray:
    x0, y0 = box_off
    ia, ib = G._ipx(a), G._ipx(b)
    st = (min(max(0, (ia[1] - y0) // f), cost_grid.shape[0] - 1),
          min(max(0, (ia[0] - x0) // f), cost_grid.shape[1] - 1))
    en = (min(max(0, (ib[1] - y0) // f), cost_grid.shape[0] - 1),
          min(max(0, (ib[0] - x0) // f), cost_grid.shape[1] - 1))
    path, _ = route_through_array(cost_grid, st, en, fully_connected=True, geometric=True)
    P = (np.array(path)[:, ::-1] * f + [x0, y0] + 0.5) / PPM
    P[0], P[-1] = a, b
    out, i, cur = [], 0, a
    while i < len(P) - 1:
        best = None
        for j in range(i + 1, len(P)):
            L = float(np.linalg.norm(P[j] - cur))
            if L > TRAVEL_MAX:
                break
            if L >= 1.5 and G.uncovered(hide, np.array([cur, P[j]])) < 0.08:
                best = j
        if best is None:
            j = i + 1
            while j < len(P) - 1 and float(np.linalg.norm(P[j + 1] - cur)) <= TRAVEL_MAX:
                j += 1
            best = j
        cur, i = P[best], best
        out.append(cur)
    out[-1] = b
    return G.clean(np.vstack([a, out]), 1.0)[1:]


def stack_aware_travel(cover: np.ndarray, tstack: np.ndarray, a: np.ndarray, b: np.ndarray,
                       soft: np.ndarray | None = None, support: np.ndarray | None = None,
                       mask: np.ndarray | None = None) -> np.ndarray:
    d = float(np.linalg.norm(b - a))
    n = max(1, int(math.ceil(d / TRAVEL_MAX)))
    straight = a + (b - a) * (np.arange(1, n + 1) / n)[:, None]
    if G.uncovered(cover, np.vstack([a, straight])) <= 0.03 * d:
        return straight
    mg = max(12.0, 0.65 * d)
    H_p, W_p = cover.shape
    x0 = max(0, int((min(a[0], b[0]) - mg) * PPM))
    y0 = max(0, int((min(a[1], b[1]) - mg) * PPM))
    x1 = min(W_p, int((max(a[0], b[0]) + mg) * PPM) + 1)
    y1 = min(H_p, int((max(a[1], b[1]) + mg) * PPM) + 1)
    sub_c = cover[y0:y1, x0:x1]
    sub_s = tstack[y0:y1, x0:x1]
    f = max(1, int(math.ceil(math.sqrt(sub_c.size / 220000))))
    if f == 1:
        sc_f, ss_f = sub_c, sub_s
        ds = lambda arr: arr[y0:y1, x0:x1]
    else:
        nh = max(2, sub_c.shape[0] // f)
        nw = max(2, sub_c.shape[1] // f)
        # Area/max-style downsampling preserves thin cover/own bridges (slicing [::f, ::f] broke them!)
        sc_f = (cv2.resize(sub_c, (nw, nh), interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
        ss_f = cv2.resize(sub_s, (nw, nh), interpolation=cv2.INTER_AREA)
        ds = lambda arr: (cv2.resize(arr[y0:y1, x0:x1], (nw, nh), interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
    cost = np.where(sc_f > 0, 1.0 + 3.5 * np.minimum(ss_f, 4), 100.0).astype(np.float32)
    hide = cover
    if soft is not None:
        sf_f = ds(soft)
        cost = np.where((sc_f == 0) & (sf_f > 0), 2.5 + 2.5 * np.minimum(ss_f, 4), cost)
        hide = cover | soft
    if support is not None:
        sp_f = ds(support)
        cost = np.where((sc_f == 0) & (cost > 50.0) & (sp_f > 0), 7.0, cost)
        hide = hide | support
    if mask is not None:
        mk_f = ds(mask)
        # Hard barrier outside subject mask so routes hug concave borders (beaks, collars, necks)
        cost = np.where((mk_f == 0) & (sc_f == 0), 2500.0, cost)
    return route_path_grid(cost, a, b, hide, (x0, y0), f)


def route_fatp(blocks: list[dict], W: float, H: float, theta5: np.ndarray, gs: float,
               alphas: dict[int, np.ndarray], mask10: np.ndarray, I_lab5: np.ndarray,
               thread_labs: list[list[float]]):
    """Reverse-order stack-aware routing:
      1. Direct short stitch;
      2. along_next (hop onto next ribbon and travel back under it);
      3. Stack-aware hidden travel under later layers;
      4. Same-colour own-ribbon travel (same RGB on top of same RGB -> invisible in renders!);
      5. Tone-compatible / flow-aligned support connector (tagged 'connector');
      6. Otherwise TRIM + JUMP."""
    shape = (int(H * PPM) + 1, int(W * PPM) + 1)
    cover = np.zeros(shape, np.uint8)
    tstack = np.zeros(shape, np.uint8)
    stats = dict(plain=0, along=0, travel=0, own_conn=0, support_conn=0, strand_conn=0, trim=0,
                 conn_travel_mm=0.0, conn_uncovered_mm=0.0)

    def add_tstack(p: np.ndarray):
        if len(p) >= 2:
            q = G._ipx(p)
            x0_, y0_ = np.maximum(q.min(0) - THREAD_PX, 0)
            x1_, y1_ = np.minimum(q.max(0) + THREAD_PX + 1, [shape[1], shape[0]])
            if x1_ > x0_ and y1_ > y0_:
                m = np.zeros((y1_ - y0_, x1_ - x0_), np.uint8)
                cv2.polylines(m, [(q - [x0_, y0_]).reshape(-1, 1, 2)], False, 1, THREAD_PX)
                tstack[y0_:y1_, x0_:x1_] = np.minimum(tstack[y0_:y1_, x0_:x1_] + m, 250)

    gh5, gw5 = I_lab5.shape[:2]

    def seg_photo_stats(a: np.ndarray, b: np.ndarray, ci: int):
        ts = np.linspace(0.0, 1.0, max(3, int(math.ceil(float(np.linalg.norm(b - a)) * 3))))
        pts = a[None] + ts[:, None] * (b - a)[None]
        xs = np.clip((pts[:, 0] / gs).astype(int), 0, gw5 - 1)
        ys = np.clip((pts[:, 1] / gs).astype(int), 0, gh5 - 1)
        sub = I_lab5[ys, xs]
        de = float(np.mean(np.linalg.norm(sub - np.float32(thread_labs[ci]), axis=1)))
        meanL = float(np.mean(sub[:, 0]))
        return de, meanL

    for blk in reversed(blocks):
        seq = blk["seq"]
        if not seq:
            blk["conns"] = []
            continue
        ci = blk["color"]
        only_lines = blk.get("only_lines", False)
        own = np.zeros(shape, np.uint8)
        for ch in seq:
            G.draw(own, ch["pts"])
        # Balanced own-ribbon zone (1.7 mm close bridges parallel shading strands cleanly while
        # keeping routed connectors smoothed and visually unobtrusive)
        own_zone = cv2.morphologyEx(own, cv2.MORPH_CLOSE,
                                    cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))) & mask10
        own_dil = cv2.dilate(own, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))) | own_zone
        if ci in alphas:
            sup = cv2.resize((alphas[ci] >= 0.05).astype(np.uint8), (shape[1], shape[0]),
                             interpolation=cv2.INTER_NEAREST)
        else:
            sup = np.zeros(shape, np.uint8)

        tone_ok5 = (np.linalg.norm(I_lab5 - np.float32(thread_labs[ci]), axis=2) <= 27.0).astype(np.uint8)
        tone_ok = cv2.resize(tone_ok5, (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST) & mask10

        def ribbon_is_orphan_speck(ch: dict) -> bool:
            """True if ch is a tiny low-contrast shading shard (<= 24 vertices) already covered by
            earlier/later layers, where paying a full machine trim is not worthwhile."""
            if only_lines or len(ch["pts"]) > 26:
                return False
            P_ch = ch["pts"]
            L_ch = float(G.arclen(P_ch)[-1])
            if L_ch > 26.0:
                return False
            # Single-strand micro-shard (<= 4 pts, < 5 mm) never justifies a full jump + trim
            if len(P_ch) <= 4 and L_ch < 5.0:
                return True
            mid = P_ch[len(P_ch) // 2]
            mx = min(gw5 - 1, max(0, int(mid[0] / gs)))
            my = min(gh5 - 1, max(0, int(mid[1] / gs)))
            a_m = float(alphas[ci][my, mx]) if ci in alphas else 1.0
            c_loc = I_lab5[my, mx]
            other_d = min((float(np.linalg.norm(c_loc - np.float32(thread_labs[j])))
                           for j in range(len(thread_labs)) if j != ci), default=0.0)
            if other_d >= 24.0:
                return False
            if a_m >= 0.85 and len(P_ch) > 12:
                return False
            return True

        def path_photo_de(P: np.ndarray) -> float:
            """Mean Lab dE between thread ci and underlying photo along polyline P (uncovered-by-cover parts)."""
            pts = []
            for p0, p1 in zip(P[:-1], P[1:]):
                if G.uncovered(cover, np.array([p0, p1])) <= 0.1 * float(np.linalg.norm(p1 - p0)):
                    continue
                n_s = max(2, int(math.ceil(float(np.linalg.norm(p1 - p0)) * 2)))
                ts = np.linspace(0.0, 1.0, n_s)
                pts.append(p0[None] + ts[:, None] * (p1 - p0)[None])
            if not pts:
                return 0.0
            Q = np.vstack(pts)
            xs = np.clip((Q[:, 0] / gs).astype(int), 0, gw5 - 1)
            ys = np.clip((Q[:, 1] / gs).astype(int), 0, gh5 - 1)
            return float(np.mean(np.linalg.norm(I_lab5[ys, xs] - np.float32(thread_labs[ci]), axis=1)))

        def tag_hybrid_path(a: np.ndarray, pts_t: np.ndarray):
            """Honest per-segment tags: 'travel' ONLY where >= 92% covered by later layers, else 'connector'."""
            P = np.vstack([a, pts_t])
            tags = []
            tr_l, tr_u = 0.0, 0.0
            for p0, p1 in zip(P[:-1], P[1:]):
                L_s = float(np.linalg.norm(p1 - p0))
                u_s = float(G.uncovered(cover, np.array([p0, p1])))
                if L_s > 1e-6 and u_s <= 0.08 * L_s:
                    tags.append("travel")
                    tr_l += L_s
                    tr_u += u_s
                else:
                    tags.append("connector")
            return tags, tr_l, tr_u

        mask_ok = mask10 | cover | own

        def smooth_vis_path(a: np.ndarray, pts_t: np.ndarray) -> np.ndarray:
            """Smooth visible 8-connected grid stair-steps after route acceptance so connectors curve organically."""
            P_full = np.vstack([a, pts_t])
            if len(P_full) >= 4:
                sm = G.smooth_poly(P_full, 1.0)
                return G.clean(G.subdivide(sm, TRAVEL_MAX), 1.0)[1:]
            return pts_t

        def decide_conn(a: np.ndarray, b: np.ndarray, next_pts: np.ndarray):
            d = float(np.linalg.norm(b - a))
            plain_max = blk["plain_max"]
            u_straight = float(G.uncovered(cover, np.array([a, b])))
            in_mk_s = float(G.uncovered(mask_ok, np.array([a, b]))) <= 0.03 * d
            if d <= plain_max:
                if u_straight <= 0.06 * d:
                    return "travel", (np.array([b]), ["travel"]), d, u_straight
                return "plain", None, 0.0, 0.0
            if d <= 4.2 and not only_lines and G.uncovered(cover | own_dil | sup | tone_ok, np.array([a, b])) <= 0.06 * d:
                return "plain", None, 0.0, 0.0
            al = G.along_next(next_pts, a, max(3.6, plain_max)) if not only_lines else None
            if al is not None and len(al) >= 2 and G.uncovered(cover, al[1:]) <= max(0.5, 0.05 * G.arclen(al)[-1]):
                return "along", al, float(G.arclen(al)[-1]), float(G.uncovered(cover, al[1:]))
            # 1. Pure hidden travel under later layers (strictly <= 8% uncovered -> super low uncovered_travel_mm!)
            t = stack_aware_travel(cover, tstack, a, b, mask=mask_ok)
            P = np.vstack([a, t])
            L = float(G.arclen(P)[-1])
            u = float(G.uncovered(cover, P))
            if u <= 0.08 * L and L <= 5.5 * d + 35.0 and float(G.uncovered(mask_ok, P)) <= 0.03 * L:
                htags, tr_l, tr_u = tag_hybrid_path(a, t)
                return "travel", (t, htags), tr_l, tr_u
            if not only_lines:
                # 2. Hybrid cover + own-zone travel (walks across own colour to dive under later layers,
                #    or glides within own closed ribbon zone; per-segment honest travel/connector tagging!)
                t_own = stack_aware_travel(cover, tstack, a, b, soft=own_dil, mask=mask_ok)
                Po = np.vstack([a, t_own])
                Lo = float(G.arclen(Po)[-1])
                out_own = float(G.uncovered(cover | own_dil, Po))
                vis_o = float(G.uncovered(cover | own, Po))
                if out_own <= max(2.2, 0.12 * Lo) and Lo <= 5.5 * d + 40.0 and vis_o <= 22.0 and float(G.uncovered(mask_ok, Po)) <= 0.03 * Lo:
                    t_own = smooth_vis_path(a, t_own)
                    htags, tr_l, tr_u = tag_hybrid_path(a, t_own)
                    return "own_conn", (t_own, htags), tr_l, tr_u
                # 3. Same-colour support / tone-compatible connector (contrast-scaled, clean off-flow cap!)
                blend_zone = sup | tone_ok
                t2 = stack_aware_travel(cover, tstack, a, b, soft=own_dil, support=blend_zone, mask=mask_ok)
                P2 = np.vstack([a, t2])
                L2 = float(G.arclen(P2)[-1])
                out_of_sup = float(G.uncovered(cover | own_dil | blend_zone, P2))
                vis_u = float(G.uncovered(cover | own, P2))
                in_mask = float(G.uncovered(mask_ok, P2)) <= 0.03 * L2
                aligned = G.along_rows(t2, a, None, cover | own, tol=36.0, field=(theta5, gs))
                de_p = path_photo_de(P2)
                if de_p <= 16.5:
                    max_vis = 36.0 if aligned else 16.0
                elif de_p <= 22.0:
                    max_vis = 28.0 if aligned else 13.0
                else:
                    max_vis = 18.0 if aligned else 9.0
                if in_mask and out_of_sup <= max(2.0, 0.12 * L2) and L2 <= 5.5 * d + 35.0 and vis_u <= max_vis:
                    t2 = smooth_vis_path(a, t2)
                    htags, tr_l, tr_u = tag_hybrid_path(a, t2)
                    return "support_conn", (t2, htags), tr_l, tr_u
                # 4. Flow-aligned strand bridge up to 15 mm inside mask, or short <= 3.5 mm stitch
                mid = (a + b) / 2.0 / gs
                th_m = float(theta5[min(gh5 - 1, max(0, int(mid[1]))), min(gw5 - 1, max(0, int(mid[0])))])
                ang_ok = abs(math.cos(math.atan2(b[1] - a[1], b[0] - a[0]) - th_m)) >= math.cos(math.radians(38))
                de_s, _ = seg_photo_stats(a, b, ci)
                if in_mk_s and ((d <= 15.0 and ang_ok and de_s <= 26.0) or (d <= 6.0 and de_s <= 28.0) or d <= 3.5):
                    n_st = max(1, int(math.ceil(d / 3.2)))
                    t = a + (b - a) * (np.arange(1, n_st + 1) / n_st)[:, None]
                    return "strand_conn", t, 0.0, 0.0
                return "trim", None, 0.0, 0.0
            else:
                # Line-only block (whiskers): connect roots within a cluster inside mask
                _, meanL = seg_photo_stats(a, b, ci)
                bright_line = thread_labs[ci][0] > 65.0
                tone_ok_l = (meanL >= 35.0) if bright_line else (meanL <= 55.0)
                if in_mk_s and (d <= 5.0 or (d <= 9.5 and tone_ok_l)):
                    n_st = max(1, int(math.ceil(d / TRAVEL_MAX)))
                    t = a + (b - a) * (np.arange(1, n_st + 1) / n_st)[:, None]
                    return "support_conn", (t, ["connector"] * len(t)), 0.0, 0.0
                return "trim", None, 0.0, 0.0

        # Route in reverse order; drop tiny low-contrast orphan ribbons that would otherwise cost a trim!
        kept_seq = list(seq)
        conns = [None] * len(kept_seq)
        i = len(kept_seq) - 2
        G.draw(cover, kept_seq[-1]["pts"])
        while i >= 0:
            a, b = kept_seq[i]["pts"][-1], kept_seq[i + 1]["pts"][0]
            kind, t, tr_l, tr_u = decide_conn(a, b, kept_seq[i + 1]["pts"])
            if kind == "trim" and ribbon_is_orphan_speck(kept_seq[i + 1]):
                kept_seq.pop(i + 1)
                conns.pop(i + 1)
                stats["pruned_orphans"] = stats.get("pruned_orphans", 0) + 1
                if i + 1 < len(kept_seq):
                    continue
                else:
                    G.draw(cover, kept_seq[i]["pts"])
                    i -= 1
                    continue
            if kind in ("travel", "own_conn", "support_conn"):
                pts_c = t[0]
                stats["conn_travel_mm"] += tr_l
                stats["conn_uncovered_mm"] += tr_u
                P_tr = np.vstack([a, pts_c])
                G.draw(cover, P_tr)
                add_tstack(P_tr)
            elif kind == "along":
                stats["conn_travel_mm"] += tr_l
                stats["conn_uncovered_mm"] += tr_u
                G.draw(cover, np.vstack([a, t]))
            elif kind == "strand_conn":
                G.draw(cover, np.vstack([a, t]))
            elif kind == "plain":
                G.draw(cover, np.array([a, b]))
            stats[kind] += 1
            conns[i + 1] = (kind, t)
            G.draw(cover, kept_seq[i]["pts"])
            i -= 1
        if len(kept_seq) >= 2 and conns[1] is not None and conns[1][0] == "trim" and ribbon_is_orphan_speck(kept_seq[0]):
            kept_seq.pop(0)
            conns.pop(0)
            conns[0] = None
            stats["trim"] -= 1
            stats["pruned_orphans"] = stats.get("pruned_orphans", 0) + 1
        blk["seq"] = kept_seq
        blk["conns"] = conns
    return stats


def emit_fatp(blocks: list[dict], W: float, H: float, threads: list[sc.Thread]) -> sc.Design:
    """Emit machine commands with 1.0 mm tie-in/tie-off, 0.1 mm DST snapping, 0.5..12.1 mm bounds."""
    d = sc.Design(W, H, threads)
    LOCK = 1.0

    def last_dir():
        st = [c for c in d.cmds[-6:] if c.op == sc.STITCH]
        for c in reversed(st[:-1]):
            v = np.array([c.x - st[-1].x, c.y - st[-1].y])
            if np.linalg.norm(v) >= 0.3:
                return v / np.linalg.norm(v)
        return None

    def tie_off():
        u = last_dir()
        if u is not None:
            p = np.array(d._pos())
            d.stitch(*(p + u * LOCK), tag="lock")
            d.stitch(*p, tag="lock")

    def tie_in(p):
        for q in p[1:]:
            v = q - p[0]
            if np.linalg.norm(v) >= 0.5:
                u = v / np.linalg.norm(v)
                d.stitch(*(p[0] + u * LOCK), tag="lock")
                d.stitch(*p[0], tag="lock")
                return

    tag_min = {"fur": 0.9, "travel": 1.0, "hop": 0.8, "connector": 1.0}
    for blk in blocks:
        d.color(blk["color"])
        for ch, cn in zip(blk["seq"], blk["conns"]):
            p, tags = ch["pts"], ch["tags"]
            if cn is None or cn[0] == "trim":
                if cn is not None:
                    tie_off()
                d.jump(*p[0], trim=cn is not None)
                d.stitch(*p[0], tag=tags[0])
                tie_in(p)
            elif cn[0] == "strand_conn":
                for q in cn[1]:
                    if np.linalg.norm(q - d._pos()) >= 0.5:
                        d.stitch(*q, tag="fur", max_len=FUR_MAX)
            elif cn[0] in ("travel", "own_conn", "support_conn"):
                pts_c, tags_c = cn[1]
                for q, tg_ in zip(pts_c, tags_c):
                    if np.linalg.norm(q - d._pos()) < 0.5:
                        continue
                    d.stitch(*q, tag=tg_, max_len=TRAVEL_MAX)
            elif cn[0] == "along":
                for j, q in enumerate(cn[1]):
                    if np.linalg.norm(q - d._pos()) < 0.5:
                        continue
                    tg_ = "connector" if j == 0 else "travel"
                    d.stitch(*q, tag=tg_, max_len=TRAVEL_MAX)
            elif np.linalg.norm(p[0] - d._pos()) >= 0.5:
                d.stitch(*p[0], tag="connector", max_len=TRAVEL_MAX)
            for q, tg in zip(p[1:], tags[1:]):
                if np.linalg.norm(q - d._pos()) < tag_min.get(tg, 0.5):
                    continue
                d.stitch(*q, tag=tg, max_len=TRAVEL_MAX if tg in ("travel", "underlay") else FUR_MAX)
        tie_off()

    out, pos, after_jump = [], None, False
    for c in d.cmds:
        if c.op in (sc.STITCH, sc.JUMP):
            c.x, c.y = round(c.x * 10) / 10, round(c.y * 10) / 10
        if c.op == sc.STITCH and pos is not None and not after_jump and math.hypot(c.x - pos[0], c.y - pos[1]) < 0.5:
            continue
        after_jump = c.op == sc.JUMP
        if c.op in (sc.STITCH, sc.JUMP):
            pos = (c.x, c.y)
        elif c.op in (sc.TRIM, sc.COLOR_CHANGE):
            pos = pos if c.op == sc.TRIM else None
        out.append(c)
    d.cmds = out
    return d


# --- 6. Flat-Art Mode --------------------------------------------------------

def run_flat_art(img: np.ndarray, mask: np.ndarray, minfo: dict, width_mm: float,
                 seed: int, log):
    """Flat-art / geometric shapes pipeline using base/'s crisp tatami/satin/concentric + pinned bean."""
    h, w = img.shape[:2]
    s = width_mm / w
    W, H = width_mm, h * s
    G.BOUNDS[:] = [W, H]
    rng = np.random.default_rng(seed)

    theta, coh = A.direction_field(img, s, sigma=max(6.0, 1.2 / s), blur=max(5.0, 1.0 / s))
    lab = A.lab_of(img)
    hp2 = A.highpass2(lab, s)
    cols, ktable, K, extra = A.palette(lab, mask, seed=seed, s=None)
    if minfo["bg_colours"]:
        bgc = np.array(minfo["bg_colours"], np.float32)
        drop = [i for i, c in enumerate(cols) if A.de76(c, bgc).min() < 12]
        if drop:
            fc = np.array(cols, np.float32)
            near = np.argmin(np.linalg.norm(cv2.GaussianBlur(lab, (0, 0), 0.6)[:, :, None, :] - fc[None, None], axis=-1), axis=2)
            mask = mask & ~np.isin(near, drop)
            cols = [c for i, c in enumerate(cols) if i not in drop]
    labs = [list(map(float, c)) for c in cols]
    names = [f"c{i + 1}" for i in range(len(labs))]
    coh_f = A.direction_field(img, s, sigma=max(1.5, 0.8 / s))[1]
    lbl, comps, comp_lines, line_lbl = G.build_regions(lab, mask, cols, s, hp2, log, coh=coh_f,
                                                       flat_thr=1.0, synthetic=True)

    def line_thread(c, j):
        d = A.de76(c, np.array(labs))
        if d[j] <= 12:
            return j
        k = int(np.argmin(d))
        if d[k] <= (12 if k < len(cols) else 15) or len(labs) >= 14:
            return k
        labs.append(list(map(float, c)))
        names.append(f"line{len(labs)}")
        return len(labs) - 1

    line_list = [(line_thread(c_, ci), q, "component") for ci, q, c_ in comp_lines]
    threads = [sc.Thread(A.lab2rgb(c), n) for c, n in zip(labs, names)]

    rth = max(2, int(round(0.45 / s)))
    for j, q, _ in line_list:
        tmp = np.zeros(mask.shape, np.uint8)
        cv2.polylines(tmp, [q.astype(np.int32).reshape(-1, 1, 2)], False, 1, rth)
        near_line = cv2.dilate(tmp, np.ones((5, 5), np.uint8)) > 0
        line_lbl[near_line & (line_lbl != 255)] = j

    kind_map = np.zeros(mask.shape, np.uint8)
    for c in comps:
        if c["kind"] in ("band", "blob"):
            x0, y0, bw, bh = c["box"]
            kind_map[y0:y0 + bh, x0:x0 + bw][c["m"]] = 1
    on_detail = {}
    for j, q, _ in line_list:
        P = G.at(q, G.arclen(q), np.linspace(0, G.arclen(q)[-1], max(2, int(G.arclen(q)[-1]))))
        v = kind_map[np.clip(P[:, 1].astype(int), 0, h - 1), np.clip(P[:, 0].astype(int), 0, w - 1)]
        a_ = on_detail.setdefault(j, [0, 0])
        a_[0] += int(v.sum())
        a_[1] += len(v)

    def far_gaps(j):
        E = [(q[0] * s, q[-1] * s) for jj, q, _ in line_list if jj == j]
        cur, n_ = E.pop(0)[1], 0
        while E:
            k = min(range(len(E)), key=lambda i: min(np.linalg.norm(E[i][0] - cur), np.linalg.norm(E[i][1] - cur)))
            a_, b_ = E.pop(k)
            d0, d1 = np.linalg.norm(a_ - cur), np.linalg.norm(b_ - cur)
            n_ += min(d0, d1) > 3.0
            cur = b_ if d0 <= d1 else a_
        return n_

    early = {j for j, (a_, b_) in on_detail.items() if a_ * s <= 1.0 and far_gaps(j) > 2}
    corridor = cv2.dilate(np.isin(line_lbl, list(early)).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    for c in comps:
        if c["kind"] not in ("band", "blob"):
            x0, y0, bw, bh = c["box"]
            c["m"] = c["m"] & ~corridor[y0:y0 + bh, x0:x0 + bw]

    per = {ci: dict(area=[], lines=[], area_mm2=0.0, line_mm=0.0) for ci in range(len(labs))}
    comp_log, kinds, edge_px = [], {}, {}
    for k, c in enumerate(comps):
        ci, cm, (x0, y0, bw, bh) = c["ci"], c["m"], c["box"]
        cp = comp_mm(c["area"])
        kind = c["kind"]
        ys, xs = np.nonzero(cm)
        if len(xs) < 4 or c["area"] < 0.3:
            continue
        holes = ndi.binary_fill_holes(cm).sum() > cm.sum() + 2
        ev, evec = np.linalg.eigh(np.cov(np.stack([xs, ys]).astype(float)) + np.eye(2) * 1e-6)
        major = math.atan2(evec[1, 1], evec[0, 1])
        if kind == "blob":
            if c["area"] >= 6 or holes:
                ps_ = G.concentric(cm, s, cp, rng, off=(x0, y0))
                tech = "concentric"
                for p in ps_:
                    if len(p) >= 2:
                        per[ci]["area"].append(G.piece(G.clean(p, 0.5), "fill", True))
            else:
                p = G.satin(cm, s, major + math.pi / 2, cp, minw=0.8, off=(x0, y0))
                tech = "satin"
                if p is not None and len(p) >= 2:
                    per[ci]["area"].append(G.piece(G.clean(p, 0.5), "satin", True))
        elif kind == "band":
            tech = "satin_column"
            cols_ = G.satin_column(cm, s, cp, off=(x0, y0))
            for z, ax, cb, wd in cols_:
                if len(z) >= 2:
                    per[ci]["area"].append(G.column_piece(z, ax, wd) if len(cols_) == 1 else G.piece(z, "satin", True))
                    comp_log.append(dict(element=f"{names[ci]}#{k}b", type="satin_branch",
                                         area_mm2=round(G.arclen(ax)[-1] * wd, 1), comp_mm=round(cb, 3)))
        else:
            tech = "tatami"
            (_, _), (rw, rh), ra = cv2.minAreaRect(np.stack([xs, ys], 1).astype(np.float32))
            ang = math.radians(ra if rw >= rh else ra + 90)
            er_ = cv2.erode(cm.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(1, int(round(0.6 / s))))
            edge_px.setdefault(ci, np.zeros(mask.shape, bool))[y0:y0 + bh, x0:x0 + bw] |= cm & (er_ == 0)
            for R in G.tatami(cm, s, ang, cp, off=(x0, y0), stop=corridor[y0:y0 + bh, x0:x0 + bw]):
                per[ci]["area"].append(G.fill_piece(R, ang))
        per[ci]["area_mm2"] += c["area"]
        kinds[tech] = kinds.get(tech, 0) + 1
        if tech != "satin_column":
            comp_log.append(dict(element=f"{names[ci]}#{k}", type=tech,
                                 area_mm2=round(c["area"], 1), comp_mm=round(cp, 3)))

    for j, q, _ in line_list:
        qm = q * s + s / 2
        L = float(G.arclen(qm)[-1])
        if L < 1.5:
            continue
        per[j]["lines"].append(G.piece(bean_pinned(qm, 3), "bean", True))
        per[j]["line_mm"] += L
        kinds["bean"] = kinds.get("bean", 0) + 1

    order = sorted([ci for ci in per if per[ci]["area"] or per[ci]["lines"]],
                   key=lambda ci: (1 if per[ci]["area"] else 0 if ci in early else 2, -per[ci]["area_mm2"]))
    blocks = []
    for ci in order:
        groups = [g for g in (per[ci]["area"], per[ci]["lines"]) if g]
        only_lines = not per[ci]["area"]
        blocks.append(dict(color=ci, groups=groups, plain_max=3.0 if only_lines else 1.5, in_order=True,
                           edge=cv2.resize(edge_px[ci].astype(np.uint8), (int(W * PPM) + 1, int(H * PPM) + 1),
                                           interpolation=cv2.INTER_NEAREST) if ci in edge_px else None))
    pos = None
    for blk in blocks:
        blk["seq"] = []
        for g in blk["groups"]:
            blk["seq"] += G.order_block([g], blk["seq"][-1]["pts"][-1] if blk["seq"] else pos)
        pos = blk["seq"][-1]["pts"][-1] if blk["seq"] else pos
    blocks = [b for b in blocks if b["seq"]]
    rstats = G.route(blocks, W, H, theta, s,
                     xing=cv2.resize(corridor.astype(np.uint8), (int(W * PPM) + 1, int(H * PPM) + 1),
                                     interpolation=cv2.INTER_NEAREST))
    design = G.emit(blocks, W, H, threads)
    meta = dict(mode="flat_art", palette_k=K, palette_extra=extra, palette_table=ktable,
                comp_log=comp_log, elements=kinds, routing=rstats, lines=len(line_list))
    return design, meta


# --- 7. Photo Thread-Painting Mode (FATP v6) ---------------------------------

def run_photo_fatp(img: np.ndarray, mask: np.ndarray, minfo: dict, width_mm: float,
                   seed: int, log):
    """Flow-Conforming Boustrophedon Wavefront Thread Painting."""
    h, w = img.shape[:2]
    s = width_mm / w
    W, H = width_mm, h * s
    G.BOUNDS[:] = [W, H]
    rng = np.random.default_rng(seed)

    lab = A.lab_of(img)
    theta_full, coh_full = A.direction_field(img, s, sigma=max(6.0, 1.2 / s), blur=max(5.0, 1.0 / s))

    # 1. Gamut-aware adaptive palette
    cols, ktable, K_base, extra = smart_palette(lab, mask, s, seed=seed, max_total=11)
    labs = [list(map(float, c)) for c in cols]
    names = [f"c{i + 1}" for i in range(len(labs))]
    log(f"palette: K_base={K_base}, +{extra} anchors/details -> {len(labs)} colours; table={ktable}")

    # 2. Working grid at 5 px/mm
    gw = int(round(W * GRID_PPM))
    gh = int(round(H * GRID_PPM))
    gs = W / gw
    img5 = cv2.resize(img, (gw, gh), interpolation=cv2.INTER_AREA)
    mask5 = cv2.resize(mask.astype(np.uint8), (gw, gh), interpolation=cv2.INTER_NEAREST) > 0
    img5_sm = cv2.GaussianBlur(img5, (0, 0), 0.9)
    I_lab = A.lab_of(img5_sm)
    C_lab = np.array(labs, np.float32)

    # 3. Multi-scale coherent direction field
    theta5, theta_sm5, coh_f5 = multiscale_flow(img5, mask5, gs)

    # 4. Strict <= 2-thread optical mixing decomposition
    W_mix = decompose_2thread(I_lab, C_lab, mask5, gs, max_span=52.0, span_pen=0.04, snap=0.14)
    K_area = len(labs)
    area_mm2 = [float(W_mix[k].sum()) * gs * gs for k in range(K_area)]
    log("colour weights (mm2):", {names[k]: round(area_mm2[k], 1) for k in range(K_area)})

    # 5. Thin crisp ridge lines (whiskers, lashes, stems)
    ridge = A.find_lines(img, mask, s, theta_full, coh_full)
    Lb = cv2.GaussianBlur(lab[..., 0], (0, 0), max(1.0, 0.15 / s))
    covered_l = np.zeros(mask.shape, np.uint8)
    pend = []
    for q, pol, con in sorted(ridge, key=lambda r: -G.arclen(r[0])[-1] * r[2]):
        xi = np.clip(q[:, 0].astype(int), 0, w - 1)
        yi = np.clip(q[:, 1].astype(int), 0, h - 1)
        if covered_l[yi, xi].mean() > 0.5:
            continue
        cv2.polylines(covered_l, [q.astype(np.int32).reshape(-1, 1, 2)], False, 1, max(3, int(1.0 / s)))
        cq = G.arclen(q)
        P = G.at(q, cq, np.linspace(0, cq[-1], 24))
        nb = np.stack([lab[np.clip(P[:, 1].astype(int) + dy, 0, h - 1),
                           np.clip(P[:, 0].astype(int) + dx, 0, w - 1)]
                       for dy in (-1, 0, 1) for dx in (-1, 0, 1)], 1)
        pick = np.argmax(nb[..., 0], 1) if pol == "bright" else np.argmin(nb[..., 0], 1)
        ext = nb[np.arange(len(P)), pick]
        c = ext[np.argsort(ext[:, 0])[int(0.9 * (len(ext) - 1)) if pol == "bright" else int(0.1 * (len(ext) - 1))]]
        T = np.gradient(P, axis=0)
        T /= np.linalg.norm(T, axis=1, keepdims=True) + 1e-9
        Nn = np.stack([-T[:, 1], T[:, 0]], 1) * (0.6 / s)
        fl = [Lb[np.clip((P + sg * Nn)[:, 1].astype(int), 0, h - 1),
                 np.clip((P + sg * Nn)[:, 0].astype(int), 0, w - 1)] for sg in (1, -1)]
        pend.append((G.smooth_poly(q, max(1.0, 0.3 / s)), pol, c, float(np.median(np.concatenate(fl))), cq[-1] * s))

    def by_pol(c, pol, fL, pool):
        ok = [k for k in pool if (labs[k][0] >= fL + 15 if pol == "bright" else labs[k][0] <= fL - 15)]
        if not ok:
            return None
        return min(ok, key=lambda k: math.hypot(labs[k][1] - c[1], labs[k][2] - c[2]) + 0.3 * abs(labs[k][0] - c[0]))

    line_list = []
    newc = []
    for q, pol, c, fL, Lmm in pend:
        k = by_pol(c, pol, fL, range(len(labs)))
        if k is not None and A.de76(c, labs[k]) <= 12:
            line_list.append((k, q, pol))
            continue
        g = next((g for g in newc if g["pol"] == pol and A.de76(g["c"], c) < 15), None)
        if g is None:
            newc.append(g := dict(pol=pol, c=c, items=[], mm=0.0))
        g["items"].append((q, fL, k))
        g["mm"] += Lmm
    made = {}
    for g in sorted(newc, key=lambda g: -g["mm"]):
        if g["mm"] >= 28 and len(labs) < 13:
            labs.append(list(map(float, g["c"])))
            names.append(f"line{len(labs)}")
            made.setdefault(g["pol"], []).append(len(labs) - 1)
            line_list += [(len(labs) - 1, q, g["pol"]) for q, _, _ in g["items"]]
        elif made.get(g["pol"]):
            k2 = min(made[g["pol"]], key=lambda t: A.de76(g["c"], labs[t]))
            line_list += [(k2, q, g["pol"]) for q, _, _ in g["items"]]
        else:
            line_list += [(k, q, g["pol"]) for q, fL, k in g["items"] if k is not None]

    def more_ext(k2, k, pol):
        return labs[k2][0] >= labs[k][0] if pol == "bright" else labs[k2][0] <= labs[k][0]
    line_list = [((made[pol][0] if pol in made and more_ext(made[pol][0], k, pol) else k), q, pol)
                 for k, q, pol in line_list]
    log(f"lines: {len(line_list)} ridge lines kept of {len(ridge)}")

    # 6. Dark-to-light sewing order + exact alpha-compositing inversion
    active_area = [k for k in range(K_area) if area_mm2[k] >= 2.0]
    area_order = sorted(active_area, key=lambda k: labs[k][0])

    rem = mask5.astype(np.float32)
    alpha_plan = {}
    future_w = {}
    cum_fut = np.zeros((gh, gw), np.float32)
    for ci in reversed(area_order):
        future_w[ci] = cum_fut.copy()
        a_ci = np.where(rem > 1e-4, W_mix[ci] / np.maximum(rem, 1e-4), 0.0)
        alpha_plan[ci] = np.clip(a_ci, 0.0, 1.0) * mask5
        rem = np.maximum(0.0, rem - W_mix[ci])
        cum_fut = cum_fut + W_mix[ci]

    # 7. Flow-Conforming Boustrophedon Wavefront Ribbons + closed-loop canvas feedback
    threads = [sc.Thread(A.lab2rgb(c), n) for c, n in zip(labs, names)]
    C_bgr = [t.rgb[::-1] for t in threads]
    canvas_bgr = np.empty((gh, gw, 3), np.uint8)
    canvas_bgr[:] = (224, 232, 236)
    canvas_cov = np.zeros((gh, gw), np.uint8)
    tpx5 = max(1, int(round(0.4 * GRID_PPM)))

    per = {ci: dict(ribbons=[], lines=[], area_mm2=0.0) for ci in range(len(labs))}
    comp_log = []
    kinds = {}
    layer_offsets = [-9.0, 9.0, -5.0, 5.0, 0.0]

    for step_idx, ci in enumerate(area_order):
        a_tgt = alpha_plan[ci].copy()

        # Closed-loop feedback strictly inside planned support (NO outward dilation smearing light over dark!)
        if step_idx > 0:
            is_final = mask5 & (future_w[ci] < 0.05)
            ref_mask = is_final & (a_tgt >= 0.10) & (canvas_cov > 0)
            if ref_mask.any():
                c_lab = A.lab_of(canvas_bgr)
                c_blur = cv2.GaussianBlur(c_lab, (0, 0), 0.8 / gs)
                v = C_lab[ci] - c_blur
                v2 = np.sum(v * v, axis=2) + 1e-4
                a_opt = np.clip(np.sum((I_lab - c_blur) * v, axis=2) / v2, 0.0, 1.0)
                a_tgt = np.where(ref_mask, 0.65 * a_opt + 0.35 * a_tgt, a_tgt)
            bare_final = is_final & (canvas_cov == 0) & (W_mix[ci] >= 0.13)
            if bare_final.any():
                a_tgt = np.where(bare_final, np.maximum(a_tgt, 0.92), a_tgt)

        alpha_plan[ci] = a_tgt

        ang_off = math.radians(layer_offsets[step_idx % len(layer_offsets)])
        smooth_shade = (coh_f5 < 0.35) & (a_tgt < 0.85) & (a_tgt >= 0.12)
        th_layer = np.where(smooth_shade, theta_sm5 + ang_off, theta5).astype(np.float32)

        raw_ribbons, cc_entries = wavefront_ribbons(a_tgt, mask5, th_layer, gs, rng,
                                                    w_eff=0.36, min_alpha=0.13, min_len=1.3)
        if not raw_ribbons:
            continue
        for gid, a_cc, cp in cc_entries:
            comp_log.append(dict(element=f"{names[ci]}#r{gid}", type="wavefront_ribbon",
                                 area_mm2=round(a_cc, 1), comp_mm=round(cp, 3)))

        n_strands = sum(r.get("n_strands", 1) for r in raw_ribbons)
        for rb in raw_ribbons:
            q5 = np.round(rb["pts"] / gs).astype(np.int32).reshape(-1, 1, 2)
            cv2.polylines(canvas_bgr, [q5], False, C_bgr[ci], tpx5)
            cv2.polylines(canvas_cov, [q5], False, 1, tpx5)

        tone_ok5 = (np.linalg.norm(I_lab - C_lab[ci], axis=2) <= 24.0) & mask5
        chained = chain_ribbons_zero_double(raw_ribbons, a_tgt, mask5, theta5, gs, tone_ok5, max_link=4.6)
        per[ci]["ribbons"] = chained
        per[ci]["area_mm2"] = area_mm2[ci]
        kinds["wavefront_ribbon"] = kinds.get("wavefront_ribbon", 0) + len(chained)
        log(f"layer {names[ci]} (order {step_idx + 1}/{len(area_order)}): "
            f"{n_strands} strands -> {len(raw_ribbons)} waves -> {len(chained)} ribbons")

    # Ridge lines (whiskers/lashes/stems) as corner-pinned bean stitches
    dist_in = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
    for j, q, pol in line_list:
        qm = q * s + s / 2
        L = float(G.arclen(qm)[-1])
        if L < 1.5:
            continue
        d_in = [dist_in[min(h - 1, max(0, int(qq[1]))), min(w - 1, max(0, int(qq[0])))] for qq in (q[0], q[-1])]
        qm = qm if d_in[0] >= d_in[1] else qm[::-1]
        bp = bean_pinned(qm, 4)
        if len(bp) >= 2:
            per[j]["lines"].append(dict(pts=G.inside_design(bp), tags=["bean"] * len(bp), rev=True))
            kinds["bean"] = kinds.get("bean", 0) + 1

    line_only_threads = [ci for ci in range(len(labs)) if ci not in area_order and per[ci]["lines"]]
    full_order = [ci for ci in area_order if per[ci]["ribbons"] or per[ci]["lines"]] + line_only_threads

    remap = {old: new for new, old in enumerate(full_order)}
    final_threads = [threads[old] for old in full_order]
    final_labs = [labs[old] for old in full_order]
    final_alphas = {remap[ci]: alpha_plan[ci] for ci in full_order if ci in alpha_plan}

    blocks = []
    pos = None
    for old_ci in full_order:
        new_ci = remap[old_ci]
        only_lines = not per[old_ci]["ribbons"]
        seq = []
        if per[old_ci]["ribbons"]:
            seq += order_ribbons(per[old_ci]["ribbons"], pos)
            pos = seq[-1]["pts"][-1]
        if per[old_ci]["lines"]:
            seq += order_ribbons(per[old_ci]["lines"], pos)
            pos = seq[-1]["pts"][-1]
        if seq:
            blocks.append(dict(color=new_ci, seq=seq, plain_max=3.0 if only_lines else 2.2,
                               only_lines=only_lines))

    # 8. Stack-aware reverse-order routing & emit
    mask10 = cv2.resize(mask.astype(np.uint8), (int(W * PPM) + 1, int(H * PPM) + 1),
                        interpolation=cv2.INTER_NEAREST)
    rstats = route_fatp(blocks, W, H, theta5, gs, final_alphas, mask10, I_lab, final_labs)
    log("routing:", {k: round(v, 1) if isinstance(v, float) else v for k, v in rstats.items()})
    design = emit_fatp(blocks, W, H, final_threads)

    meta = dict(mode="fatp_wavefront_v6", palette_k=K_base, palette_extra=extra, palette_table=ktable,
                comp_log=comp_log, elements=kinds, routing=rstats, lines=len(line_list))
    return design, meta


# --- Main CLI ----------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--width-mm", type=float, default=120.0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    t0 = time.time()
    cv2.setRNGSeed(args.seed)
    log = lambda *a: print(f"[{time.time() - t0:6.1f}s]", *a, flush=True)

    img = cv2.imread(args.image)
    if img is None:
        raise SystemExit(f"cannot read image: {args.image}")
    h, w = img.shape[:2]
    s = args.width_mm / w
    W, H = args.width_mm, h * s

    mask, minfo = A.subject_mask(img, args.width_mm)
    log("analysis:", minfo, f"subject={mask.mean():.2f}")

    if minfo["synthetic"]:
        design, meta = run_flat_art(img, mask, minfo, args.width_mm, args.seed, log)
    else:
        design, meta = run_photo_fatp(img, mask, minfo, args.width_mm, args.seed, log)

    cc = [c.color for c in design.cmds if c.op == sc.COLOR_CHANGE]
    assert len(cc) == len(set(cc)), f"colour sewn in >1 block: {cc}"
    ops = [c.op for c in design.cmds]
    assert not any(a == b == sc.JUMP for a, b in zip(ops, ops[1:])), "consecutive jumps"

    m = sc.metrics(design)
    out = args.out
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    sc.render(design, out + "_render.png")
    sc.write_emb_svg(design, out + ".emb.svg", name=os.path.basename(out))

    m.update(
        mode=meta["mode"],
        palette=dict(k=meta["palette_k"], extra=meta["palette_extra"], k_table=meta["palette_table"],
                     threads=[dict(name=t.name, rgb="#%02X%02X%02X" % t.rgb) for t in design.threads]),
        pull_compensation=meta["comp_log"],
        elements=meta["elements"],
        mask=minfo,
        routing={k: round(v, 1) if isinstance(v, float) else v for k, v in meta["routing"].items()},
        lines=meta["lines"],
        runtime_s=round(time.time() - t0, 1),
    )
    with open(out + "_metrics.json", "w") as f:
        json.dump(m, f, indent=1)
    assert m["too_long"] == 0, f"too_long={m['too_long']}"
    assert m["too_short"] == 0, f"too_short={m['too_short']}"
    log("done:", {k: m[k] for k in ("colors", "stitches", "trims", "stack_p99", "share_1_5mm",
                                     "too_short", "too_long", "uncovered_travel_mm", "runtime_s")})


if __name__ == "__main__":
    main()
