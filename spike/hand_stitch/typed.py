"""Typed elements: split an image into objects, give each object ONE stitch type, sew each type by fixed rules.

Rules follow Ink/Stitch (lib/elements/satin_column, lib/stitches/running_stitch, tatami_fill), re-implemented:
  run / bean  centreline resampled so no stitch is longer than RUN_LEN and no curve deviates > RUN_TOL;
              bean = every stitch sewn forward-back-forward.
  satin       two rails + rungs. A rung's ends sit on the two rails; the next rung is placed when either end has
              moved SATIN_SPACING measured across the previous rung (Ink/Stitch _stitch_distance), so the outer side of
              a curve keeps its density and the inner side gets short-stitch inset. Zigzag a0 b0 a1 b1 ...
              Underlay: centre walk (width > 1.5 mm), plus contour walk (width > 4 mm). Pull comp per side.
  tatami      parallel rows at one angle, fixed brick offsets (base/generate.tatami), never random.
No rng anywhere: the same image gives the same stitches.

Flat art: `segment_flat` -> objects (watershed on the Lab gradient, so a gradient is one object and two touching
colours are two), lines lifted out and the objects under them completed. Photos: generate.py keeps its strand
layer for texture and uses `feature_elements` here for eyes/noses (satin or fill) and whiskers (run)."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time

import cv2
import networkx as nx
import numpy as np
from scipy import ndimage as ndi
from skimage.morphology import reconstruction, skeletonize
from skimage.segmentation import watershed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "base"))
import analysis as A  # noqa: E402
import generate as G  # noqa: E402  (base/generate.py)
import stitchcore as sc  # noqa: E402

RUN_LEN, RUN_TOL = 2.5, 0.15  # mm
SATIN_SPACING = 0.4  # mm between rungs (Ink/Stitch default zigzag spacing)
SATIN_MAX = 7.0  # mm: wider bands are tatami
LINE_MAX = 1.3  # mm: narrower objects are lines (run/bean)
SHORT_DIST, SHORT_INSET = 0.25, 0.15  # inset every other rung end where that rail's points are closer than this
DBGF = bool(os.environ.get("DBGF"))
TYPE_RGB = {"fill": (70, 130, 220), "gradient": (150, 90, 210), "satin": (240, 160, 40), "ring": (240, 110, 40),
            "dot": (230, 60, 60), "line": (20, 20, 20), "texture": (80, 170, 90)}


# --- geometry helpers ------------------------------------------------------------------------------------------

def smooth(P, sig, closed=False, pin=True):
    if sig <= 0 or len(P) < 5:
        return P
    mode = "wrap" if closed else "nearest"
    Q = np.stack([ndi.gaussian_filter1d(P[:, i], sig, mode=mode) for i in (0, 1)], 1)
    if not closed and pin:
        Q[0], Q[-1] = P[0], P[-1]
    return Q


def resample(P, step):
    cum = G.arclen(P)
    return G.at(P, cum, np.linspace(0, cum[-1], max(2, int(math.ceil(cum[-1] / step)) + 1)))


def skeleton_graph(sk):
    ys, xs = np.nonzero(sk)
    idx = {(y, x): i for i, (y, x) in enumerate(zip(ys, xs))}
    g = nx.Graph()
    g.add_nodes_from(range(len(ys)))
    for (y, x), i in idx.items():
        for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
            j = idx.get((y + dy, x + dx))
            if j is not None:
                g.add_edge(i, j, weight=math.hypot(dy, dx))
    return g, np.stack([xs, ys], 1).astype(np.float64)


def medial_axis(m):
    """The object's single centreline in px: the longest cycle of its skeleton if it has one (a ring), else the
    skeleton's longest path (spurs and side branches dropped). Returns (polyline px, closed)."""
    sk = skeletonize(m)
    if sk.sum() < 2:
        return None, False
    g, xy = skeleton_graph(sk)
    g = g.subgraph(max(nx.connected_components(g), key=len)).copy()
    cyc = nx.cycle_basis(g)
    big = [c for c in cyc if len(c) >= 12]
    if big:
        c = max(big, key=len)
        return xy[c], True
    a = next(iter(g.nodes))
    d = nx.single_source_dijkstra_path_length(g, a)
    u = max(d, key=d.get)
    d, paths = nx.single_source_dijkstra(g, u)
    v = max(d, key=d.get)
    return xy[paths[v]], False


def inside(m, P):
    h, w = m.shape
    xi, yi = np.round(P[:, 0]).astype(int), np.round(P[:, 1]).astype(int)
    ok = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
    r = np.zeros(len(P), bool)
    r[ok] = m[yi[ok], xi[ok]]
    return r


# --- run / bean ------------------------------------------------------------------------------------------------

def run_points(P, max_len=RUN_LEN, tol=RUN_TOL, min_len=0.6):
    """Ink/Stitch-style running stitch: from each needle point take the farthest point along the line such that the
    stitch is <= max_len and every skipped point lies within tol of it. Deterministic."""
    P = resample(P, 0.1)
    out, i = [P[0]], 0
    while i < len(P) - 1:
        j = i + 1
        while j + 1 < len(P):
            c = P[j + 1]
            if np.linalg.norm(c - P[i]) > max_len:
                break
            d = c - P[i]
            n = np.array([-d[1], d[0]]) / (np.linalg.norm(d) + 1e-9)
            if np.abs((P[i + 1:j + 1] - P[i]) @ n).max(initial=0) > tol:
                break
            j += 1
        out.append(P[j])
        i = j
    Q = np.array(out)
    if len(Q) > 2 and np.linalg.norm(Q[-1] - Q[-2]) < min_len:
        Q = np.vstack([Q[:-2], Q[-1:]])
    return Q


def bean_points(P, **kw):
    Q = run_points(P, **kw)
    out = [Q[0]]
    for a, b in zip(Q[:-1], Q[1:]):
        out += [b, a, b]
    return np.array(out)


# --- satin -----------------------------------------------------------------------------------------------------

def centreline(m, s, step_mm=0.05):
    """The object's centreline in px, sampled every step_mm: a closed loop for a ring; for an open band the skeleton's
    longest path with its narrowing ends dropped and re-extended straight to the boundary (no corner spurs, no bent
    ends). Returns (Q px, unit tangents, closed)."""
    ax, closed = medial_axis(m)
    if ax is None or len(ax) < 3:
        return None, None, False
    if not closed:  # the longest path ends in a corner spur: cut a half-width off each end, re-extend straight below
        dt = cv2.distanceTransform(np.pad(m.astype(np.uint8), 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
        dtp = dt[np.round(ax[:, 1]).astype(int), np.round(ax[:, 0]).astype(int)]
        r = 1.2 * float(dtp.max())
        # ends where the band narrows (corner spurs, an oblique cut) are dropped: there the skeleton bends away
        ok = np.nonzero(dtp >= 0.85 * np.median(dtp))[0]
        if len(ok) >= 3:
            ax = ax[ok[0]:ok[-1] + 1]
        # normals from an axis smoothed over ~ the band width: a bent skeleton end must not fan the rungs
        ax = smooth(ax, max(2.0, 0.8 / s, 0.75 * r / 1.2), False, pin=False)
    else:
        ax = smooth(ax, max(2.0, 0.8 / s), closed)
    if closed:
        ax = np.vstack([ax, ax[:1]])
    step = step_mm / s
    Q = resample(ax, step)
    if closed:
        T = np.gradient(np.vstack([Q[-2:-1], Q[:-1], Q[1:2]]), axis=0)[1:-1]
        T = np.vstack([T, T[:1]])
    else:
        T = np.gradient(Q, axis=0)
        k = min(len(Q) - 1, int(0.5 / s / step))  # end tangents over 0.5 mm, not the last pixel step
        T[0], T[-1] = Q[k] - Q[0], Q[-1] - Q[-1 - k]
    T /= np.linalg.norm(T, axis=1, keepdims=True) + 1e-9
    if not closed:  # the skeleton stops ~half a width short of each end
        ext = []
        for sg, q, t in ((-1, Q[0], T[0]), (1, Q[-1], T[-1])):
            e = []
            for k in range(1, int(4.0 / s / step)):
                p = q + sg * t * k * step
                if not inside(m, p[None])[0]:
                    break
                e.append(p)
            ext.append(e)
        Q = np.vstack(ext[0][::-1] + [Q] + ext[1])
        T = np.vstack([np.repeat(T[:1], len(ext[0]), 0), T, np.repeat(T[-1:], len(ext[1]), 0)])
    return Q, T, closed


def band_rails(m, s, comp):
    """Rails of a band from its centreline: per axis sample, the distance to the boundary along the normal on each
    side. Returns (axis mm, L mm, R mm, closed, width)."""
    Q, T, closed = centreline(m, s)
    if Q is None:
        return None
    step = 0.05 / s
    N = np.stack([-T[:, 1], T[:, 0]], 1)
    steps = np.arange(0, SATIN_MAX / s + 4, 0.25)
    hw = []
    for sg in (1, -1):
        ins = np.stack([inside(m, Q + sg * N * t) for t in steps], 1)
        first_out = np.argmin(np.concatenate([ins, np.zeros((len(Q), 1), bool)], 1), axis=1)
        hw.append(steps[np.maximum(first_out - 1, 0)] + 0.5)  # the boundary lies between last-in and first-out
    hl, hr = np.array(hw[0]), np.array(hw[1])
    keep = (hl + hr) * s >= 0.4
    Q, N, hl, hr = Q[keep], N[keep], hl[keep], hr[keep]
    if len(Q) < 3:
        return None
    # half-widths smoothed along the axis: pixel steps of the boundary must not become a ragged edge
    hl, hr = ndi.gaussian_filter1d(hl, 0.3 / s / step, mode="wrap" if closed else "nearest"), \
        ndi.gaussian_filter1d(hr, 0.3 / s / step, mode="wrap" if closed else "nearest")
    width = float(np.median(hl + hr)) * s
    c = comp / s
    Lr, Rr = Q + N * (hl + c)[:, None], Q - N * (hr + c)[:, None]
    return Q * s, Lr * s, Rr * s, closed, width


def satin_rungs(L, R, spacing=SATIN_SPACING, closed=False):
    """Pick rungs from dense rail pairs: the next rung when either end has moved `spacing` across the previous rung
    (Ink/Stitch _stitch_distance); a rung whose ends would step backwards along a rail is skipped (inside of a
    tight bend)."""
    keep, p = [0], 0
    for j in range(1, len(L)):
        r = R[p] - L[p]
        n = np.array([-r[1], r[0]]) / (np.linalg.norm(r) + 1e-9)
        dl, dr = (L[j] - L[p]) @ n, (R[j] - R[p]) @ n
        if max(abs(dl), abs(dr)) >= spacing and dl * dr >= -1e-9:
            keep.append(j)
            p = j
    if not closed and keep[-1] != len(L) - 1:
        keep.append(len(L) - 1)
    a, b = L[keep].copy(), R[keep].copy()
    # short-stitch inset: where a rail's consecutive points are closer than SHORT_DIST, every other one moves
    # SHORT_INSET of the rung towards the other rail (no pile of needle holes on the inside of a curve)
    for P, O in ((a, b), (b, a)):
        d = np.r_[np.inf, np.linalg.norm(np.diff(P, axis=0), axis=1)]
        sel = (d < SHORT_DIST) & (np.arange(len(P)) % 2 == 1)
        P[sel] += (O[sel] - P[sel]) * SHORT_INSET
    return a, b


def zigzag(a, b, max_len=8.0):
    pts = []
    for i, (p, q) in enumerate(zip(a, b)):
        if np.linalg.norm(q - p) > max_len:  # split stitch, split point staggered between rungs
            m = p + (q - p) * (0.45 if i % 2 else 0.55)
            pts += [p, m, q]
        else:
            pts += [p, q]
    return np.array(pts)


def radial_rails(m, s, comp):
    """Rails of a ring whose outline and hole are both star-shaped around the hole's centre (iris round a pupil, a
    target ring): rungs on rays from that centre, rails sampled every 0.002 rad. None if either contour is not
    star-shaped (then the medial-axis rails are used)."""
    cnts, hier = cv2.findContours(np.pad(m.astype(np.uint8), 2), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    outer = [c for c, hh in zip(cnts, hier[0]) if hh[3] < 0]
    holes = [c for c, hh in zip(cnts, hier[0]) if hh[3] >= 0]
    if not outer or not holes:
        return None
    O = max(outer, key=cv2.contourArea).reshape(-1, 2).astype(np.float64) - 2 + 0.5
    I = max(holes, key=cv2.contourArea).reshape(-1, 2).astype(np.float64) - 2 + 0.5
    mo = cv2.moments(I.astype(np.float32))
    if mo["m00"] <= 0:
        return None
    c = np.array([mo["m10"] / mo["m00"], mo["m01"] / mo["m00"]])
    th = np.linspace(-math.pi, math.pi, int(2 * math.pi / 0.002), endpoint=False)
    rr = []
    for C in (I, O):
        C = smooth(C, 1.5, closed=True)
        d = C - c
        a = np.unwrap(np.arctan2(d[:, 1], d[:, 0]))
        da = np.diff(np.r_[a, a[:1] + (a[-1] - a[0] + np.sign(a[-1] - a[0]) * 1e-9)])
        if abs(abs(a[-1] - a[0]) - 2 * math.pi) > 0.3 or (np.sign(np.median(da)) * da < -0.05).any():
            return None  # not star-shaped around c
        o = np.argsort(np.mod(a, 2 * math.pi))
        aa, r = np.mod(a, 2 * math.pi)[o], np.linalg.norm(d, axis=1)[o]
        rr.append(np.interp(np.mod(th, 2 * math.pi), aa, r, period=2 * math.pi))
    ri, ro = rr
    if (ro - ri).min() * s < 0.2:
        return None
    u = np.stack([np.cos(th), np.sin(th)], 1)
    L = c + u * ri[:, None]  # no compensation into the hole: it would bury the nested part (pupil) sewn before
    R = c + u * (ro + comp / s)[:, None]
    L, R = np.vstack([L, L[:1]]), np.vstack([R, R[:1]])
    Q = (L + R) / 2
    return Q * s, L * s, R * s, True, float(np.median(ro - ri)) * s


def satin_element(m, s, area_mm2, off):
    """Satin chunk for a band or ring mask (crop px), offset `off` px. Returns (piece, info) or None."""
    comp = G.comp_mm(area_mm2)
    r = (object_stats(m, s)["holes"] == 1 and radial_rails(m, s, comp)) or band_rails(m, s, comp)
    if r is None:
        return None
    Q, L, R, closed, width = r
    o = np.array(off, np.float64) * s + s / 2
    Q, L, R = Q + o, L + o, R + o
    a, b = satin_rungs(L, R, closed=closed)
    if closed:  # overlap the seam by two rungs
        a, b = np.vstack([a, a[1:3]]), np.vstack([b, b[1:3]])
    z = zigzag(a, b)
    under = []
    if width > 1.5:
        under.append(run_points(Q, 2.5, 0.3))  # centre walk
    if width > 4.0 and not closed:  # contour underlay 0.4 mm inside both rails, out on one, back on the other
        ia, ib = a + (b - a) * 0.12, b + (a - b) * 0.12
        under = [np.vstack([run_points(ia, 2.5, 0.3), run_points(ib[::-1], 2.5, 0.3)])]
    if under:
        U = np.vstack(under)
        if closed:
            fwd = (np.vstack([U, z]), ["underlay"] * len(U) + ["satin"] * len(z))
            pts, tags = fwd
            piece = dict(pts=G.inside_design(pts), tags=tags, rev=False)
        elif width > 4.0:  # contour underlay ends where it started: satin forward
            pts = np.vstack([U, z])
            tags = ["underlay"] * len(U) + ["satin"] * len(z)
            zr = zigzag(a[::-1], b[::-1])
            Ur = np.vstack([run_points((a + (b - a) * 0.12)[::-1], 2.5, 0.3), run_points(b + (a - b) * 0.12, 2.5, 0.3)])
            piece = dict(pts=G.inside_design(pts), tags=tags, rev=False,
                         alt=G.inside_design(np.vstack([Ur, zr])))
        else:  # centre walk out, satin back: enters and leaves at the same end
            zb = zigzag(a[::-1], b[::-1])
            pts = np.vstack([U, zb])
            tags = ["underlay"] * len(U) + ["satin"] * len(zb)
            Ur = U[::-1]
            piece = dict(pts=G.inside_design(pts), tags=tags, rev=False,
                         alt=G.inside_design(np.vstack([Ur, z])))
    else:
        piece = G.piece(z, "satin", True)
    return piece, dict(width=round(width, 2), closed=closed, comp=round(comp, 3), rungs=len(a))


# --- flat-art segmentation ---------------------------------------------------------------------------------------

def _merge_similar(lbl, lab_b, mean_of, max_de):
    """Union adjacent labels whose mean colours are within max_de (gradient pieces, arcs reunited under a line)."""
    pairs = set()
    for A_, B_ in ((lbl[:, :-1], lbl[:, 1:]), (lbl[:-1, :], lbl[1:, :])):
        d = (A_ != B_) & (A_ > 0) & (B_ > 0)
        pairs |= set(zip(A_[d].tolist(), B_[d].tolist()))
    par = {}

    def f(x):
        while par.get(x, x) != x:
            x = par[x]
        return x
    for a, b in sorted(pairs):
        ra, rb = f(a), f(b)
        if ra != rb and A.de76(mean_of[a], mean_of[b]) < max_de:
            par[max(ra, rb)] = min(ra, rb)
    if not par:
        return lbl
    lut = np.arange(lbl.max() + 1)
    for k in range(len(lut)):
        lut[k] = f(k)
    return lut[lbl]


def segment_flat(lab, mask, s, edge_de=5.0, merge_de=8.0):
    """Objects of a flat image: watershed of the Lab gradient (dE per px) from edge-free seeds, then adjacent
    objects of near-equal mean colour merged. A smooth gradient has no edge inside, so it stays one object."""
    b = cv2.GaussianBlur(lab, (0, 0), 0.7)
    g = np.sqrt(sum(cv2.Sobel(b[..., i], cv2.CV_32F, 1, 0) ** 2 + cv2.Sobel(b[..., i], cv2.CV_32F, 0, 1) ** 2
                    for i in range(3))) / 8.0
    seeds = (g < edge_de) & mask
    n, mk, st, _ = cv2.connectedComponentsWithStats(seeds.astype(np.uint8), connectivity=4)
    small = st[:, cv2.CC_STAT_AREA] < 4
    small[0] = True
    mk[small[mk]] = 0
    lbl = watershed(g, mk, mask=mask)
    means = ndi.mean(b[..., 0], lbl, np.arange(lbl.max() + 1)), ndi.mean(b[..., 1], lbl, np.arange(lbl.max() + 1)), \
        ndi.mean(b[..., 2], lbl, np.arange(lbl.max() + 1))
    mean_of = np.stack(means, 1)
    return _merge_similar(lbl, b, mean_of, merge_de), g


def object_stats(m, s):
    dt = cv2.distanceTransform(np.pad(m.astype(np.uint8), 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    sk = skeletonize(m)
    w = 2 * dt[sk] * s if sk.any() else np.array([2 * dt.max() * s])
    cnts, hier = cv2.findContours(m.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    holes = sum(1 for c, hh in zip(cnts, hier[0]) if hh[3] >= 0 and cv2.contourArea(c) * s * s >= 0.5)
    area = float(m.sum()) * s * s
    wmed, w90 = float(np.median(w)), float(np.percentile(w, 90))
    return dict(area=area, wmed=wmed, w90=w90, wmax=float(2 * dt.max() * s), holes=holes,
                elong=area / max(wmed, 1e-6) ** 2, length=float(sk.sum()) * s)


def classify(st, grad):
    """One stitch type per object, from geometry only."""
    if st["w90"] <= LINE_MAX and st["length"] >= 1.5:
        return "line"
    if grad:
        return "gradient"
    uniform = st["w90"] <= 1.6 * st["wmed"]
    if st["holes"] == 1 and st["w90"] <= SATIN_MAX and uniform:
        return "ring"
    if st["holes"] == 0 and st["w90"] <= SATIN_MAX and uniform and st["elong"] >= 3.0:
        return "satin"
    if st["holes"] == 0 and st["wmax"] <= 3.0:
        return "dot"  # small compact shape: one satin across it
    return "fill"


def flat_elements(lab, mask, s, cols, log):
    """Objects with types for flat art. Lines are lifted out first and the objects under them completed, so a line
    across a ring leaves the ring whole (the line is sewn on top)."""
    lbl, gm = segment_flat(lab, mask, s)
    h, w = lbl.shape
    objs = ndi.find_objects(lbl)
    line_px = np.zeros((h, w), bool)
    lines = []
    for k, sl in enumerate(objs, 1):
        if sl is None:
            continue
        m = lbl[sl] == k
        st = object_stats(m, s)
        if classify(st, False) == "line":
            line_px[sl] |= m
            lines.append((k, sl, m))
    # complete what lies under the lines: their pixels take the nearest non-line label (background included)
    known = ~line_px
    _, (iy, ix) = ndi.distance_transform_edt(~known, return_indices=True)
    full = np.where(line_px, lbl[iy, ix], lbl)
    full[~mask & ~line_px] = 0
    b = cv2.GaussianBlur(lab, (0, 0), 0.7)
    n = full.max() + 1
    mean_of = np.stack([ndi.mean(b[..., i], np.where(line_px, 0, full), np.arange(n)) for i in range(3)], 1)
    full = _merge_similar(full, b, np.nan_to_num(mean_of), 8.0)
    fc = np.array(cols, np.float32)
    els = []
    for k, sl in enumerate(ndi.find_objects(full), 1):
        if sl is None or k in {l[0] for l in lines}:
            continue
        m = full[sl] == k
        if line_px[sl].any():  # pixels taken over from a line keep only what a 0.4 mm opening keeps (no bumps)
            r_ = max(1, int(round(0.4 / s)))
            op = cv2.morphologyEx(np.pad(m, r_).astype(np.uint8), cv2.MORPH_OPEN,
                                  cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r_ + 1,) * 2))[r_:-r_, r_:-r_] > 0
            m = m & (op | ~line_px[sl])
        if m.sum() * s * s < 0.4:
            continue
        own = m & ~line_px[sl] & (gm[sl] < 5.0)  # colour spread without edges and line pixels
        px = b[sl][own if own.sum() >= 3 else m]
        spread = float(np.percentile(A.de76(px, px.mean(0)), 90))
        st = object_stats(m, s)
        kind = classify(st, spread > 10.0 and st["area"] > 20)
        q = np.argmin(np.linalg.norm(px[:, None] - fc[None], axis=-1), 1)
        ci = int(np.bincount(q, minlength=len(fc)).argmax())
        els.append(dict(kind=kind, sl=sl, m=m, ci=ci, st=st, spread=round(spread, 1), k=k))
    for k, sl, m in lines:
        px = b[sl][m]
        q = np.argmin(np.linalg.norm(px[:, None] - fc[None], axis=-1), 1)
        els.append(dict(kind="line", sl=sl, m=m, ci=int(np.bincount(q, minlength=len(fc)).argmax()),
                        st=object_stats(m, s), under=full[sl][m]))
    cnt = {}
    for e in els:
        cnt[e["kind"]] = cnt.get(e["kind"], 0) + 1
    log("objects:", cnt)
    return els, full


def line_paths(m, s, off):
    """Centrelines of a line object (mm): the main centreline (straight ends, see centreline) and any other skeleton
    branch >= 1 mm that lies away from it (a fork, a crossing line of the same colour)."""
    o = np.array(off, np.float64)
    Q, _, closed = centreline(m, s, 0.1)
    if Q is None:
        return []
    out = [(Q + o) * s + s / 2]
    near = np.zeros(m.shape, np.uint8)
    cv2.polylines(near, [Q.astype(np.int32).reshape(-1, 1, 2)], closed, 1, max(3, int(round(1.2 / s))))
    for p in A.trace_skeleton(skeletonize(m) & (near == 0)):
        if len(p) * s < 1.0:
            continue
        q = np.array([(x, y) for y, x in p], np.float64) + o
        out.append(smooth(q, max(1.0, 0.3 / s)) * s + s / 2)
    return out


# --- stitches per type -----------------------------------------------------------------------------------------

def element_pieces(e, s, lab_b, cols, log):
    """Deterministic stitches for one typed element. Returns [(thread, piece)] and a log record."""
    y0, x0 = e["sl"][0].start, e["sl"][1].start
    m, st, kind = e["m"], e["st"], e["kind"]
    comp = G.comp_mm(st["area"])
    rec = dict(type=kind, area_mm2=round(st["area"], 1), comp_mm=round(comp, 3), width=round(st["wmed"], 2))
    out = []
    if kind in ("satin", "ring"):
        r = satin_element(m, s, st["area"], (x0, y0))
        if r is not None:
            out.append((e["ci"], r[0]))
            rec.update(r[1])
            return out, rec
        kind = rec["type"] = "fill"
    if kind == "dot":
        ys, xs = np.nonzero(m)
        ev, evec = np.linalg.eigh(np.cov(np.stack([xs, ys]).astype(float)) + np.eye(2) * 1e-6)
        p = G.satin(m, s, math.atan2(evec[1, 1], evec[0, 1]) + math.pi / 2, comp, minw=0.6, off=(x0, y0))
        if p is not None and len(p) >= 2:
            out.append((e["ci"], G.piece(G.clean(p, 0.5), "satin", True)))
        return out, rec
    if kind == "line":
        for q in line_paths(m, s, (x0, y0)):
            if G.arclen(q)[-1] >= 1.0:
                out.append((e["ci"], G.piece(bean_points(q) if st["wmed"] >= 0.5 else run_points(q), "bean", True)))
        return out, rec
    ys, xs = np.nonzero(m)
    (_, _), (rw, rh), ra = cv2.minAreaRect(np.stack([xs, ys], 1).astype(np.float32))
    ang = math.radians(ra if rw >= rh else ra + 90)
    if kind == "gradient":  # one tatami per palette shade, same angle: bands of the gradient, never mixed at random
        fc = np.array(cols, np.float32)
        q = np.argmin(np.linalg.norm(lab_b[e["sl"]][:, :, None] - fc[None, None], axis=-1), 2)
        q = G.mode_filter(q.astype(np.uint8), len(cols), 7)
        rec["shades"] = []
        for ci in np.unique(q[m]):
            sub = m & (q == ci)
            if sub.sum() * s * s < 1.0:
                continue
            rec["shades"].append(int(ci))
            if object_stats(sub, s)["holes"]:  # a ring of the gradient (radial): rows follow it round
                for p in contour_fill(sub, s, (x0, y0)):
                    out.append((int(ci), G.piece(G.inside_design(p), "fill", True)))
                continue
            for R in tatami_sections(sub, s, ang, G.comp_mm(sub.sum() * s * s), (x0, y0), stop=e.get("stop")):
                out.append((int(ci), G.fill_piece(R, ang)))
        return out, rec
    for R in tatami_sections(m, s, ang, comp, (x0, y0), stop=e.get("stop")):
        out.append((e["ci"], G.fill_piece(R, ang)))
    return out, rec


def contour_fill(m, s, off, row=0.35):
    """Ink/Stitch-like contour fill: rows are the shape's inward offsets every `row` mm (both edges of a ring band),
    outermost first, each row starting next to where the last ended. Steps <= 1.5 mm join rows into one piece."""
    m8 = np.pad(m.astype(np.uint8), 2)
    dist = cv2.distanceTransform(m8, cv2.DIST_L2, 5) * s
    o = np.array(off, np.float64) - 2
    path, k = [], 0
    while True:
        cnts, _ = cv2.findContours((dist > row / 2 + k * row).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        rings = [smooth((c.reshape(-1, 2).astype(np.float64) + o + 0.5) * s, 2.0, closed=True) for c in cnts]
        rings = [np.vstack([r, r[:1]]) for r in rings if len(r) >= 8 and G.arclen(np.vstack([r, r[:1]]))[-1] >= 1.5]
        if not rings:
            break
        while rings:
            pos = path[-1][-1] if path else rings[0][0]
            j = int(np.argmin([np.min(np.linalg.norm(r[:-1] - pos, axis=1)) for r in rings]))
            r = rings.pop(j)
            i = int(np.argmin(np.linalg.norm(r[:-1] - pos, axis=1)))
            path.append(run_points(np.vstack([r[i:-1], r[:i + 1]]), 2.5, 0.1))
        k += 1
    out = [[path[0]]] if path else []
    for r in path[1:]:
        (out[-1].append(r) if np.linalg.norm(r[0] - out[-1][-1][-1]) <= 1.5 else out.append([r]))
    return [G.clean(np.vstack(g), 0.5) for g in out]


def tatami_sections(m, s, ang, comp, off, max_jump=float(os.environ.get("MAXJ", 0.8)), stop=None):
    """base tatami rows, with a section split wherever consecutive rows' ends move more than max_jump mm (the edge
    runs nearly along the rows there): the turn between rows then stays a short stitch along the edge."""
    out = []
    for R in G.tatami(m, s, ang, comp, off=off, stop=stop):
        cur = [R[0]]
        for P in R[1:]:
            if max(np.linalg.norm(P[0] - cur[-1][0]), np.linalg.norm(P[-1] - cur[-1][-1])) > max_jump:
                out.append(cur)
                cur = []
            cur.append(P)
        out.append(cur)
    return out


def _feature_cands(cm, D, b1, mask, s):
    """Compact, contrasting, inside-the-subject components of a feature mask (see feature_elements)."""
    n, cl, st, cen = cv2.connectedComponentsWithStats(cm, connectivity=8)
    h, w = cm.shape
    cands = []
    for i in range(1, n):
        x, y, bw, bh, npx = st[i]
        if not 2.0 <= npx * s * s <= 400.0:
            continue
        x0, y0, x1, y1 = max(0, x - 2), max(0, y - 2), min(w, x + bw + 2), min(h, y + bh + 2)
        fh = ndi.binary_fill_holes(cl[y0:y1, x0:x1] == i)
        cnt = max(cv2.findContours(fh.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=cv2.contourArea)
        hl = cv2.convexHull(cnt)
        (_, _), (rw, rh), _ = cv2.minAreaRect(cnt)
        sol = fh.sum() / max(cv2.contourArea(hl) + 0.5 * cv2.arcLength(hl, True), 1.0)
        if sol < 0.75 or max(rw, rh) / max(min(rw, rh), 1.0) > 3.0:
            continue
        rr = max(2, int(round(1.0 / s)))  # a 1 mm ring around it: inside the subject, and contrasting
        X0, Y0, X1, Y1 = max(0, x0 - rr), max(0, y0 - rr), min(w, x1 + rr), min(h, y1 + rr)
        big = np.zeros((Y1 - Y0, X1 - X0), np.uint8)
        big[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = fh
        ring = (cv2.dilate(big, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rr + 1,) * 2)) > 0) & (big == 0)
        if DBGF: print("cand", round(npx * s * s, 1), round(float(mask[Y0:Y1, X0:X1][ring].mean()), 2), cen[i] * s)
        if mask[Y0:Y1, X0:X1][ring].mean() < 0.95:
            continue  # on the subject's outline: a cut-off piece of the scene, not a feature
        de_v = float(D[y0:y1, x0:x1][fh].mean())
        hm = np.zeros(fh.shape, np.uint8)  # compact features are convex: the hull closes a notch (a pupil on the lid)
        cv2.fillPoly(hm, [hl], 1)
        fh = (hm > 0) & mask[y0:y1, x0:x1]
        px = b1[y0:y1, x0:x1][fh]
        full = np.zeros((h, w), bool)
        full[y0:y1, x0:x1] = fh
        cands.append(dict(m=fh, off=(x0, y0), c=np.median(px, 0), area=float(fh.sum()) * s * s, m_full=full,
                          de=de_v, ctr=cen[i] * s,
                          cx=min(w - 1, int(cen[i][0])), cy=min(h - 1, int(cen[i][1]))))
    return cands


def feature_elements(lab, mask, s, log, max_n=8, min_de=22.0):
    """Photo features (eyes, nose, lips, beak, spots), generic: pixels whose colour stands out from their 4 mm
    surroundings (dE between a 0.25 mm and a 4 mm blur >= min_de) form components; a feature is one that is compact
    (filled solidity >= 0.75, elongation <= 3, 2..400 mm2) and not one of a crowd (>= 2 alike within 8 mm = texture,
    e.g. tabby spots). Inside it, Lab k-means (2-3 clusters, kept only if they differ by dE >= 20) splits the main
    colour from nested parts >= 0.3 mm2 (pupil, catchlight). Nothing here knows what an eye is.
    Returns [dict(m, off, c, area, de, nested=[dict(m, off, c, area)])] with px crop masks."""
    b1 = cv2.GaussianBlur(lab, (0, 0), max(0.8, 0.25 / s))
    # two surround scales: 4 mm finds pupils/nostrils, 8 mm finds an iris that fills its own 4 mm surround; two
    # weightings: plain dE (dark eyes on skin, pupils) and chroma x2 (iris, nose, lips, beak differ in hue more
    # than fur/skin, which vary mostly in lightness). Candidates of both, deduplicated below.
    h, w = mask.shape
    r1 = max(1, int(round(0.3 / s)))
    ell = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r1 + 1,) * 2)
    blurs = [cv2.GaussianBlur(lab, (0, 0), sg / s) for sg in (4.0, 8.0)]
    cands = []
    for wv in (np.array([1.0, 1.0, 1.0], np.float32), np.array([1.0, 2.0, 2.0], np.float32)):
        D = np.max([np.linalg.norm((b1 - bb) * wv, axis=2) for bb in blurs], 0)
        cm = cv2.morphologyEx(cv2.morphologyEx(((D >= min_de) & mask).astype(np.uint8), cv2.MORPH_OPEN, ell),
                              cv2.MORPH_CLOSE, ell)
        cands += _feature_cands(cm, D, b1, mask, s)
    cands = [c for c in cands if not any(o is not c and o["area"] > c["area"] and o["m_full"][c["cy"], c["cx"]]
                                         for o in cands)]
    keep = [c for c in cands if sum(1 for o in cands if o is not c and A.de76(o["c"], c["c"]) < 15
                                    and np.linalg.norm(o["ctr"] - c["ctr"]) < 8.0) < 2]
    keep = sorted(keep, key=lambda c: -c["de"] * math.sqrt(c["area"]))[:max_n]
    for f in keep:
        x0, y0 = f["off"]
        sub = b1[y0:y0 + f["m"].shape[0], x0:x0 + f["m"].shape[1]]
        Lf = float(np.median(sub[f["m"]][:, 0]))
        f["nested"] = []
        # nested parts by lightness against the feature's median: much darker (pupil) or much brighter (catchlight);
        # shading inside the feature (a shadowed upper iris) stays part of it
        edge = f["m"] & ~(cv2.erode(np.pad(f["m"], 1).astype(np.uint8), np.ones((3, 3), np.uint8))[1:-1, 1:-1] > 0)
        rim = np.zeros_like(f["m"])
        for part in (f["m"] & (sub[..., 0] < Lf - 20), f["m"] & (sub[..., 0] > Lf + 25)):
            part = cv2.morphologyEx(part.astype(np.uint8), cv2.MORPH_OPEN, np.ones((2, 2), np.uint8)) > 0
            # a slit pupil touches the dark eyelid line at its tips: an opening of 0.3 mm detaches the thin line,
            # the cores away from the outline are nested parts (grown back inside the part), the rest is rim
            r_ = max(1, int(round(0.3 / s)))
            ell_ = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r_ + 1,) * 2)
            core = cv2.morphologyEx(part.astype(np.uint8), cv2.MORPH_OPEN, ell_)
            near_edge = cv2.dilate(edge.astype(np.uint8), ell_) > 0
            nn, ncl, nst, _ = cv2.connectedComponentsWithStats(core, connectivity=8)
            used = np.zeros_like(part)
            for i in range(1, nn):
                # grown back over the whole part (geodesic reconstruction), short of the outline
                lim = (part & ~near_edge).astype(np.uint8)
                pm = reconstruction((ncl == i).astype(np.uint8) & lim, lim) > 0
                if (ncl == i)[edge].any() or pm.sum() * s * s < 0.3:
                    continue
                used |= pm
                f["nested"].append(dict(m=pm, off=(x0, y0), c=np.median(lab[y0:y0 + pm.shape[0], x0:x0 + pm.shape[1]][pm], 0),
                                        area=float(pm.sum()) * s * s))
            nn, ncl, _, _ = cv2.connectedComponentsWithStats((part & ~used).astype(np.uint8), connectivity=8)
            touch = np.unique(ncl[edge & part & ~used])
            rim |= np.isin(ncl, touch[touch > 0])  # dark/bright bits on the outline (eyelid line) go back to the fur
        hull_px = max(1, int(f["m"].sum()))
        f["m"] = f["m"] & ~rim
        own = f["m"] & ~np.any([p["m"] for p in f["nested"]] or [np.zeros_like(f["m"])], 0)
        # shortcut: only simple features (one dominant colour round small nested cores) are typed; a layered one
        # (husky eye: fur + dark rim + blue iris + pupil, girl's eye: skin + sclera + iris) stays in the fur until
        # features are decomposed into stacked parts
        hp = lab[f["m_full"]].astype(np.float32)  # colour spread over the hull: cat iris 12-13, husky/girl eye 21-28
        spread = float(np.median(np.linalg.norm(hp - np.median(hp, 0), axis=1)))
        f["simple"] = own.sum() >= 0.6 * hull_px and rim.sum() <= 0.15 * hull_px and spread <= 16.0
        if f["nested"]:  # the core must sit near the middle (pupil), else radial rails fan out from an edge speck
            core = max(f["nested"], key=lambda p: p["m"].sum())["m"]
            hy, hx = np.nonzero(f["m"] | core)
            cy_, cx_ = np.nonzero(core)
            off_c = np.hypot(cy_.mean() - hy.mean(), cx_.mean() - hx.mean()) / np.sqrt(len(hy) / np.pi)
            f["off_c"] = off_c
            f["simple"] = f["simple"] and off_c <= 0.6  # cat irises 0.13 and 0.45, husky white patch 1.5
        if own.any():  # the lit side's colour (75th percentile of L, unblurred): shading must not darken the thread
            px = lab[y0:y0 + own.shape[0], x0:x0 + own.shape[1]][own]
            f["c"] = px[np.argsort(px[:, 0])[int(0.75 * (len(px) - 1))]]
        if f["nested"]:
            f["m"] = f["m"] & ~np.any([p["m"] for p in f["nested"]], 0)
    # plain patches (no nested core) were petal shadows and hair highlights as often as noses: only stacked
    # features (a ring round a core: eyes) are typed; shortcut: noses/mouths stay in the fur until a plain patch
    # can be told from shading
    log("feature core offsets:", [round(f.get("off_c", -1), 2) for f in keep])
    keep = [f for f in keep if f["nested"] and f.get("simple", True)]
    log("features (area mm2, dE, nested):", [(round(f["area"], 1), round(f["de"]), len(f["nested"])) for f in keep])
    return keep


def feature_pieces(feats, s):
    """Typed stitches for photo features: [(Lab colour, needle points mm, tag, kind)]. A feature around a nested part
    (iris around a pupil) is a ring satin (radial stitches); a solid one is a satin across it when <= SATIN_MAX wide,
    else tatami; nested parts are satin/dots, sewn after their feature."""
    out = []

    def one(m, off, c, area):
        st = object_stats(m, s)
        e = dict(kind="ring" if st["holes"] == 1 and st["wmax"] <= SATIN_MAX else
                 ("dot" if st["wmax"] <= SATIN_MAX else "fill"),
                 sl=(slice(off[1], off[1] + m.shape[0]), slice(off[0], off[0] + m.shape[1])), m=m, ci=0, st=st)
        ps, rec = element_pieces(e, s, None, None, None)
        for _, p in ps:  # no underlay: the photo router may sew a piece backwards (satin before its underlay)
            tags = p.get("tags") or ["satin"] * len(p["pts"])
            k0 = next((i for i, tg in enumerate(tags) if tg != "underlay"), 0)
            out.append((c, p["pts"][max(0, k0 - 1):], tags[k0], rec["type"]))
    for f in feats:
        # the satin covers the whole feature except its biggest nested part (pupil): catchlights sit on top of it
        big = [n["m"] for n in f["nested"] if n["area"] >= 1.5]
        m = ndi.binary_fill_holes(f["m"] | np.any([n["m"] for n in f["nested"]] or [np.zeros_like(f["m"])], 0))
        if big:
            m &= ~max(big, key=np.sum)
        one(m, f["off"], f["c"], f["area"])
        for n in f["nested"]:
            one(n["m"], n["off"], n["c"], n["area"])
    return out


def run_there_and_back(q):
    """Whisker / thin line: running stitch root -> tip -> root (ends where it started, next one starts nearby)."""
    r = run_points(q, 2.0, 0.1)
    return np.vstack([r, r[-2::-1]])


def type_map(els, shape, img):
    vis = (img.astype(np.float32) * 0.35 + 255 * 0.65).astype(np.uint8)
    for e in els:
        r, g_, b = TYPE_RGB[e["kind"]]
        sub = vis[e["sl"]]
        sub[e["m"]] = (0.35 * sub[e["m"]] + 0.65 * np.array((b, g_, r))).astype(np.uint8)
    y = 18
    for k, (r, g_, b) in TYPE_RGB.items():
        cv2.rectangle(vis, (8, y - 12), (22, y + 2), (b, g_, r), -1)
        cv2.putText(vis, k, (28, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
        y += 20
    return vis


def sew(per, labs, z_of, W, H, theta, s, edges=None):
    """per: thread -> [piece]; z_of: thread -> sort key (sewn ascending). One block per thread. edges: thread -> px
    mask of its fills' inside edge (0.6 mm), where a connector may run as an edge walk (Ink/Stitch travels on the
    outline too) instead of a trim."""
    G.BOUNDS[:] = [W, H]
    sz = (int(W * G.PPM) + 1, int(H * G.PPM) + 1)
    ed = {ci: cv2.resize(e.astype(np.uint8), sz, interpolation=cv2.INTER_NEAREST) for ci, e in (edges or {}).items()}
    blocks = [dict(color=ci, groups=[per[ci]], plain_max=1.5, in_order=True, edge=ed.get(ci))
              for ci in sorted(per, key=z_of) if per[ci]]
    pos = None
    for blk in blocks:
        blk["seq"] = G.order_block(blk["groups"], pos)
        pos = blk["seq"][-1]["pts"][-1] if blk["seq"] else pos
    blocks = [b for b in blocks if b["seq"]]
    rstats = G.route(blocks, W, H, theta, s)
    threads = [sc.Thread(A.lab2rgb(c), f"c{i + 1}") for i, c in enumerate(labs)]
    return G.emit(blocks, W, H, threads), rstats


def main_flat(img, mask, minfo, s, args, log):
    h, w = img.shape[:2]
    W, H = args.width_mm, h * s
    lab = A.lab_of(img)
    cols, ktable, K, extra = A.palette(lab, mask, seed=args.seed, s=None)
    if minfo["bg_colours"]:  # anti-aliased rims in the background colour are fabric, never a thread
        bgc = np.array(minfo["bg_colours"], np.float32)
        fc = np.array(cols, np.float32)
        near = np.argmin(np.linalg.norm(cv2.GaussianBlur(lab, (0, 0), 0.6)[:, :, None, :] - fc[None, None], axis=-1), 2)
        drop = [i for i, c in enumerate(cols) if A.de76(c, bgc).min() < 12]
        mask = mask & ~np.isin(near, drop)
        cols = [c for i, c in enumerate(cols) if i not in drop]
    log("palette:", [np.round(c).astype(int).tolist() for c in cols])
    labs = [list(map(float, c)) for c in cols]
    els, full = flat_elements(lab, mask, s, cols, log)
    b = cv2.GaussianBlur(lab, (0, 0), 0.7)
    # A line thread whose lines all lie on tatami fills (grass ticks, rays on the sky, outlines between fills) is
    # sewn BEFORE the fills, which leave a corridor for it: its connectors then hide under the fills (no trim per
    # line). Lines over satin, rings, dots or bare fabric go on top, sewn last.
    fillk = {e["k"] for e in els if e["kind"] in ("fill", "gradient")}
    early = {}
    for e in els:
        if e["kind"] == "line":
            ok = float(np.isin(e["under"], list(fillk)).mean()) >= 0.9
            early[e["ci"]] = early.get(e["ci"], True) and ok
    corridor = np.zeros(full.shape, np.uint8)
    for e in els:
        if e["kind"] == "line" and early[e["ci"]]:
            corridor[e["sl"]] |= e["m"].astype(np.uint8)
    corridor = cv2.dilate(corridor, np.ones((3, 3), np.uint8)) > 0
    for e in els:
        if e["kind"] in ("fill", "gradient"):
            e["stop"] = corridor[e["sl"]]
            e["m"] = e["m"] & ~e["stop"]
    log("line threads sewn first (fills leave a corridor):", sorted(f"c{ci + 1}" for ci, v in early.items() if v))
    per, recs, zkey, edges = {}, [], {}, {}
    rank = {"fill": 0, "gradient": 0, "dot": 1, "satin": 1, "ring": 1, "line": 2}
    for e in els:
        if e["kind"] == "fill":
            er = cv2.erode(e["m"].astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(1, int(round(0.6 / s))))
            edges.setdefault(e["ci"], np.zeros(full.shape, bool))[e["sl"]] |= e["m"] & (er == 0)
        ps, rec = element_pieces(e, s, b, cols, log)
        rec["thread"] = f"c{e['ci'] + 1}"
        recs.append(rec)
        for ci, p in ps:
            per.setdefault(ci, []).append(p)
            # z-order: big fills first, then satin/dots, lines last (on top); within a rank bigger first
            k = (-1 if e["kind"] == "line" and early[e["ci"]] else rank[e["kind"]], -e["st"]["area"])
            zkey[ci] = min(zkey.get(ci, k), k)
    theta, _ = A.direction_field(img, s, sigma=max(6.0, 1.2 / s), blur=max(5.0, 1.0 / s))
    design, rstats = sew(per, labs, lambda ci: zkey[ci], W, H, theta, s, edges)
    return design, dict(elements=recs, routing={k: round(v, 1) for k, v in rstats.items()}, palette_k=K), \
        type_map(els, full.shape, img)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--width-mm", type=float, default=120)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--crops", default="", help="x,y,size;... in mm: zoomed renders (30 px/mm) next to the photo")
    args = ap.parse_args()
    t0 = time.time()
    log = lambda *a: print(f"[{time.time() - t0:6.1f}s]", *a, flush=True)
    img = cv2.imread(args.image)
    s = args.width_mm / img.shape[1]
    mask, minfo = A.subject_mask(img, args.width_mm)
    if not minfo["synthetic"]:
        sys.exit("typed.py main handles flat art; photos go through generate.py")
    design, info, tmap = main_flat(img, mask, minfo, s, args, log)
    finish(design, info, tmap, img, args, t0)


def crop(design, img, s, cx, cy, size, path):
    W, H = design.width_mm, design.height_mm
    x0, y0 = float(np.clip(cx - size / 2, 0, W - size)), float(np.clip(cy - size / 2, 0, H - size))
    sub = sc.Design(size, size, design.threads, [sc.Cmd(c.x - x0, c.y - y0, c.op, c.color, c.tag) for c in design.cmds])
    sc.render(sub, path, ppm=30)
    r = cv2.imread(path)
    ph = img[int(y0 / s):int((y0 + size) / s), int(x0 / s):int((x0 + size) / s)]
    cv2.imwrite(path, np.hstack([cv2.resize(ph, (r.shape[1], r.shape[0]), interpolation=cv2.INTER_CUBIC), r]))


def finish(design, info, tmap, img, args, t0):
    out = args.out
    m = sc.metrics(design)
    sc.render(design, out + "_render.png")
    sc.render(design, out + "_debug.png", debug=True)
    sc.write_emb_svg(design, out + ".emb.svg", name=os.path.basename(out))
    cv2.imwrite(out + "_types.png", tmap)
    s = args.width_mm / img.shape[1]
    for i, c in enumerate(filter(None, getattr(args, "crops", "").split(";"))):
        cx, cy, size = map(float, c.split(","))
        crop(design, img, s, cx, cy, size, out + f"_crop{i}.png")
    m.update(info, runtime_s=round(time.time() - t0, 1))
    json.dump(m, open(out + "_metrics.json", "w"), indent=1, default=float)
    assert m["too_long"] == 0, m["too_long"]
    print(json.dumps({k: v for k, v in m.items() if k != "elements"}, indent=1, default=float))


if __name__ == "__main__":
    main()
