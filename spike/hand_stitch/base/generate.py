#!/usr/bin/env python3
"""Photo -> hand-like machine stitches (spike). See SPEC.md.

python3 generate.py samples/cat_vibrissae.jpg --width-mm 120 --out out/cat [--hints hints.json]
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import deque

import cv2
import numpy as np
import networkx as nx
from scipy import ndimage as ndi
from scipy.spatial import cKDTree
from skimage.graph import route_through_array
from skimage.morphology import skeletonize

import analysis as A
import stitchcore as sc

DBG = bool(__import__("os").environ.get("DBG"))
EULER = not __import__("os").environ.get("NO_EULER")
PPM, THREAD_PX = 10.0, 4  # coverage raster: identical to stitchcore.metrics
MIN_LEN, FUR_MAX, TRAVEL_MAX = 1.0, 7.0, 2.5


def comp_mm(area_mm2):
    return float(np.clip(0.1 + 0.015 * math.sqrt(area_mm2), 0.1, 0.6))


def arclen(p):
    return np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])


def at(p, cum, t):
    return np.stack([np.interp(t, cum, p[:, 0]), np.interp(t, cum, p[:, 1])], 1)


def clean(p, min_len=MIN_LEN):
    """Drop needle points closer than min_len to the previous kept one (the end point always survives)."""
    out = [p[0]]
    for q in p[1:]:
        if np.linalg.norm(q - out[-1]) >= min_len:
            out.append(q)
    if len(p) > 1 and np.linalg.norm(p[-1] - out[-1]) > 1e-9:
        if len(out) > 1:
            out[-1] = p[-1]
        else:
            out.append(p[-1])
    return np.array(out)


def run_stitches(p, rng, lo, hi, phase=True):
    """Running stitches of random length lo..hi along polyline p; random phase staggers neighbouring lines."""
    cum = arclen(p)
    L = cum[-1]
    t = [0.0]
    x = rng.uniform(0.35, 1.0) * rng.uniform(lo, hi) if phase else rng.uniform(lo, hi)
    while x < L - 0.6 * lo:
        t.append(x)
        x += rng.uniform(lo, hi)
    t.append(L)
    return clean(at(p, cum, np.array(t)))


def extend(p, c):
    """Pull compensation: extend both ends along the end tangent by c mm."""
    if len(p) < 2 or c <= 0:
        return p
    d0, d1 = p[0] - p[min(2, len(p) - 1)], p[-1] - p[max(0, len(p) - 3)]
    d0, d1 = d0 / (np.linalg.norm(d0) + 1e-9), d1 / (np.linalg.norm(d1) + 1e-9)
    return np.vstack([p[0] + d0 * c, p, p[-1] + d1 * c])


# --- fur streamlines (Jobard & Lefer 1997, dtest = 0.5 dsep) -----------------------------------

def streamlines(core, allow, theta, s, dsep, rng, feather=1.0, step=0.2, min_len=2.0, gap_fill=True, seeds=None,
                cnt=None):
    """Jobard-Lefer evenly spaced streamlines, then a gap-fill pass: core pixels the 0.4 mm thread does not reach get
    extra (shorter, closer) streamlines, so fabric does not show between strands. `cnt` (shared per colour) counts the
    strands over each pixel: no seed on a covered pixel, no strand runs on where 2 already lie (stack cap)."""
    h, w = core.shape
    grid = {}
    cnt = np.zeros(core.shape, np.uint8) if cnt is None else cnt
    tpx = max(1, int(round(0.4 / s)))

    def mark(p):
        q = (p / s).astype(np.int32)
        x0_, y0_ = np.maximum(q.min(0) - tpx, 0)
        x1_, y1_ = q.max(0) + tpx + 1
        m = np.zeros((min(h, y1_) - y0_, min(w, x1_) - x0_), np.uint8)
        cv2.polylines(m, [(q - [x0_, y0_]).reshape(-1, 1, 2)], False, 1, tpx)
        cnt[y0_:y0_ + m.shape[0], x0_:x0_ + m.shape[1]] += m

    def ok(m, x, y):
        px, py = int(x / s), int(y / s)
        return 0 <= px < w and 0 <= py < h and m[py, px]

    def near(x, y, r):
        i, j = int(x / dsep), int(y / dsep)
        r2 = r * r
        for a in (i - 1, i, i + 1):
            for b in (j - 1, j, j + 1):
                for qx, qy in grid.get((a, b), ()):
                    if (qx - x) ** 2 + (qy - y) ** 2 < r2:
                        return True
        return False

    def direc(x, y, prev, jit):
        a = theta[min(h - 1, int(y / s)), min(w - 1, int(x / s))] + jit
        d = (math.cos(a), math.sin(a))
        return d if d[0] * prev[0] + d[1] * prev[1] >= 0 else (-d[0], -d[1])

    def integrate(x, y, d, jit, budget, dtest):
        pts, out = [], 0.0
        for _ in range(3000):
            d1 = direc(x, y, d, jit)
            d2 = direc(x + d1[0] * step / 2, y + d1[1] * step / 2, d1, jit)
            if d2[0] * d[0] + d2[1] * d[1] < 0.87:  # > 30 deg turn in one step: singularity
                break
            nx, ny = x + d2[0] * step, y + d2[1] * step
            if not ok(allow, nx, ny) or near(nx, ny, dtest) or cnt[min(h - 1, int(ny / s)), min(w - 1, int(nx / s))] >= 2:
                break
            if not ok(core, nx, ny):
                out += step
                if out > budget:
                    break
            pts.append((nx, ny))
            x, y, d = nx, ny, d2
        return pts

    lines, queue = [], deque()

    seeds = core if seeds is None else seeds

    def seed(x, y, sep, dtest, mlen):
        if not ok(seeds, x, y) or near(x, y, sep) or cnt[int(y / s), int(x / s)] >= 1:
            return
        jit = math.radians(rng.uniform(-7, 7))
        a = theta[int(y / s), int(x / s)] + jit
        d = (math.cos(a), math.sin(a))
        fwd = integrate(x, y, d, jit, rng.uniform(0, feather), dtest)
        bwd = integrate(x, y, (-d[0], -d[1]), jit, rng.uniform(0, feather), dtest)
        p = np.array(bwd[::-1] + [(x, y)] + fwd)
        if arclen(p)[-1] < mlen:
            return
        for qx, qy in p:
            grid.setdefault((int(qx / dsep), int(qy / dsep)), []).append((qx, qy))
        mark(p)
        lines.append(p)
        queue.append(p)

    def run(cand, sep, dtest, mlen):
        for x, y in cand[rng.permutation(len(cand))]:
            seed(x, y, sep, dtest, mlen)
            while queue:
                p = queue.popleft()
                for i in range(0, len(p), 2):
                    j0, j1 = max(0, i - 1), min(len(p) - 1, i + 1)
                    t = p[j1] - p[j0]
                    n = np.array([-t[1], t[0]]) / (np.linalg.norm(t) + 1e-9)
                    for sg in (1, -1):
                        seed(p[i][0] + sg * sep * n[0], p[i][1] + sg * sep * n[1], sep, dtest, mlen)

    ys, xs = np.nonzero(seeds)
    k = max(1, int(dsep / s))
    sel = (ys % k == 0) & (xs % k == 0)
    run(np.stack([xs[sel], ys[sel]], 1) * s, dsep, 0.5 * dsep, min_len)
    if gap_fill:
        for it in range(3):
            cov = np.zeros(core.shape, np.uint8)
            th = max(1, int(round(0.4 / s)))  # thread width: slits between diverging strands show fabric
            for p in lines:
                cv2.polylines(cov, [(p / s).astype(np.int32).reshape(-1, 1, 2)], False, 1, th)
            holes = core & (cov == 0)
            if holes.sum() < 0.01 * core.sum():
                break
            gy, gx = np.nonzero(holes)
            pick = rng.permutation(len(gx))[: max(1, len(gx) // 2)]
            run(np.stack([gx[pick], gy[pick]], 1) * s + s / 2, 0.5 * dsep, 0.35 * dsep, 1.0)
    return lines


# --- satin / fills / eyes / nose / whiskers -------------------------------------------------------

def satin(mask, s, angle, comp, row=0.2, minw=1.0, maxlen=FUR_MAX, off=(0, 0)):
    """Zigzag satin: stitches along `angle`, alternating edges every `row` mm across it (each edge gets a needle point
    every 2*row = 0.4 mm, the usual satin density). Spans over maxlen get a staggered split point."""
    ys, xs = np.nonzero(mask)
    if len(xs) < 4:
        return None
    X, Y = (xs + 0.5 + off[0]) * s, (ys + 0.5 + off[1]) * s
    c, sn = math.cos(angle), math.sin(angle)
    u, v = X * c + Y * sn, -X * sn + Y * c
    bins = np.floor((v - v.min()) / row).astype(int)
    pts, side = [], 0
    for b in range(bins.max() + 1):
        sel = bins == b
        if not sel.any():
            continue
        lo, hi, vv = u[sel].min(), u[sel].max(), v.min() + (b + 0.5) * row
        mid, half = (lo + hi) / 2, max(hi - lo, minw) / 2 + comp
        e = mid - half if side == 0 else mid + half
        q = np.array((e * c - vv * sn, e * sn + vv * c))
        if pts and np.linalg.norm(q - pts[-1]) > maxlen:  # split long spans, staggered between rows
            pts.append(pts[-1] + (q - pts[-1]) * (0.45 if b % 2 else 0.55))
        pts.append(q)
        side ^= 1
    return np.array(pts)


def contour_mm(mask, s, off=(0, 0)):
    cnts, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
    return (np.vstack([c, c[:1]]) + 0.5 + np.array(off)) * s


def concentric(mask, s, comp, rng, row=0.4, off=(0, 0)):
    """Round blob (iris, eye-spot, dot): rings from the outside in (every contour of each inset level, so blobs with a
    hole or a split core are filled whole), each ring started next to where the previous one ended. Ring stitches
    are clamp(0.25 x circumference, 0.8, 2.0) mm so small rings stay round."""
    m = cv2.dilate(np.pad(mask.astype(np.uint8), 4), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
                   iterations=max(1, int(round(comp / s / 1.0))))
    off = np.array((off[0] - 4, off[1] - 4))
    dist = cv2.distanceTransform(m, cv2.DIST_L2, 5) * s
    path, k = [], 0
    while True:
        cnts, _ = cv2.findContours((dist > 0.2 + k * row).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        rings = [(np.vstack([c.reshape(-1, 2), c.reshape(-1, 2)[:1]]).astype(np.float64) + 0.5 + off) * s for c in cnts]
        rings = [r for r in rings if arclen(r)[-1] >= 1.6]
        if not rings:
            break
        while rings:
            pos = path[-1][-1] if path else rings[0][0]
            j = int(np.argmin([np.min(np.linalg.norm(r[:-1] - pos, axis=1)) for r in rings]))
            ring = rings.pop(j)
            i = int(np.argmin(np.linalg.norm(ring[:-1] - pos, axis=1)))
            ring = np.vstack([ring[i:-1], ring[:i + 1]])
            st = float(np.clip(0.25 * arclen(ring)[-1], 0.8, 2.0))
            path.append(run_stitches(ring, rng, 0.85 * st, st, phase=False))
        k += 1
    if not path:
        return []
    # rings joined by a step <= 1.5 mm form one piece; a longer step (across a pupil or a notch) starts a new piece
    out = [[path[0]]]
    for r in path[1:]:
        (out[-1].append(r) if np.linalg.norm(r[0] - out[-1][-1][-1]) <= 1.5 else out.append([r]))
    return [clean(np.vstack(g), 0.5) for g in out]


def double_run(p, rng, lo=1.4, hi=1.8):
    r = run_stitches(p, rng, lo, hi, phase=False)
    return np.vstack([r, r[-2::-1]])


def bean(p, passes=3):
    """Bean stitch along a line: each 1.5..3.2 mm stitch sewn forward-back-forward (3 passes), ending at the far end, so
    the piece may be sewn from either end. Curves get shorter stitches (resampled at 1.6 mm where radius < 5 mm)."""
    cum = arclen(p)
    L = cum[-1]
    n = max(1, int(math.ceil(L / 2.8)))
    q = at(p, cum, np.linspace(0, L, n + 1))
    q = clean(q, 1.0)
    out = [q[0]]
    for a, b in zip(q[:-1], q[1:]):
        out += [b, a, b] if passes >= 3 else [b]
    if passes == 4:  # back to the start with a single run (root -> tip -> root): the next line starts near this one's root
        out += list(q[-2::-1])
    return np.array(out)


def smooth_poly(q, sig):
    """Gaussian smoothing of a polyline's coordinates by index (ends pinned)."""
    if len(q) < 5 or sig <= 0:
        return q
    from scipy.ndimage import gaussian_filter1d
    r = np.stack([gaussian_filter1d(q[:, i], sig, mode="nearest") for i in (0, 1)], 1)
    r[0], r[-1] = q[0], q[-1]
    return r


def tatami(core, s, angle, comp, row=0.4, L=3.5, off=(0, 0), stop=None, margin=1.2):
    """Tatami fill rows along `angle`, 0.4 mm apart, clipped to the region (sampled every 0.1 mm), each row segment
    extended by comp at both ends (pull compensation; at most 0.15 mm into a line corridor `stop`). Needle points sit
    on a global brick grid (row-to-row offset L/3), >= margin mm from the row ends. Row segments are grouped into
    monotone sections (each row segment overlaps exactly one in the next row); returns a list of sections, each a list
    of row polylines (needle points, mm) oriented along +u, top to bottom."""
    ys, xs = np.nonzero(core)
    if len(xs) < 3:
        return []
    X, Y = (xs + 0.5 + off[0]) * s, (ys + 0.5 + off[1]) * s
    c, sn = math.cos(angle), math.sin(angle)
    u, v = X * c + Y * sn, -X * sn + Y * c
    us = np.arange(u.min() - 0.3, u.max() + 0.3, 0.1)
    h, w = core.shape
    secs, prev = [], []
    for k, vv in enumerate(np.arange(v.min() + row / 2, v.max(), row)):
        px = ((us * c - vv * sn) / s - off[0]).astype(int)
        py = ((us * sn + vv * c) / s - off[1]).astype(int)
        ins = (px >= 0) & (px < w) & (py >= 0) & (py < h)
        ins[ins] = core[py[ins], px[ins]]
        d = np.diff(np.concatenate([[0], ins.astype(np.int8), [0]]))
        segs = []
        for a, b in zip(np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]):
            ea = eb = comp
            if stop is not None:
                ia, ib = max(a - 2, 0), min(b + 1, len(us) - 1)
                ea = 0.0 if stop[min(h - 1, max(0, py[ia])), min(w - 1, max(0, px[ia]))] else ea
                eb = 0.0 if stop[min(h - 1, max(0, py[ib])), min(w - 1, max(0, px[ib]))] else eb
            raw = us[b - 1] - us[a] + 0.1
            if raw < 0.5:
                continue
            # compensation capped at a quarter of the row: a 0.1 mm row at an apex is not stretched into a 1.3 mm flat top
            ea, eb = min(ea, 0.25 * raw), min(eb, 0.25 * raw)
            ua, ub = us[a] - 0.05 - ea, us[b - 1] + 0.05 + eb
            if ub - ua < 0.8:
                continue
            g0 = (k % 3) * L / 3
            grid = g0 + L * np.arange(math.ceil((ua - g0) / L), math.floor((ub - g0) / L) + 1)
            uu = np.concatenate([[ua], grid[(grid > ua + margin) & (grid < ub - margin)], [ub]])
            gl = np.diff(uu)  # no row stitch longer than L + 0.5 (margins left 4-7 mm streaks at row ends)
            if gl.max() > L + 0.5:
                uu = np.concatenate([np.linspace(u0, u1, int(math.ceil((u1 - u0) / L)) + 1)[:-1] for u0, u1 in zip(uu[:-1], uu[1:])] + [[ub]])
            segs.append((ua, ub, np.stack([uu * c - vv * sn, uu * sn + vv * c], 1)))
        cur, taken = [], set()
        for ua, ub, P in segs:
            # continue the section of the most-overlapping segment above (a split or merge continues one branch)
            ov = sorted([q for q in prev if q[0] < ub and ua < q[1] and q[2] not in taken],
                        key=lambda q: -(min(ub, q[1]) - max(ua, q[0])))
            si = ov[0][2] if ov else None
            if si is not None:
                taken.add(si)
            else:
                secs.append([])
                si = len(secs) - 1
            secs[si].append(P)
            cur.append((ua, ub, si))
        prev = cur
    return secs


def skip_row(R):
    """One section sewn as rows 0, 2, 4, ... then back up ..., 5, 3, 1 (alternating direction): every turn is a ~0.8 mm
    stitch along the edge (no sub-0.5 mm row turns), entry and exit at the same end."""
    out, fwd = [], True
    for r in list(R[0::2]) + list(R[1::2])[::-1]:
        out.append(r if fwd else r[::-1])
        fwd = not fwd
    return np.vstack(out)


def fill_piece(R, ang, tag="fill"):
    """A tatami section as a chunk that may start at either end of the section (top or bottom row)."""
    a, b = inside_design(skip_row(R)), inside_design(skip_row(R[::-1]))
    return dict(pts=a, tags=[tag] * len(a), rev=True, alt=b, ang=ang)


def satin_column(comp_m, s, comp, row=0.2, off=(0, 0)):
    """Satin across a narrow band (1.2..7 mm): stitches perpendicular to the smoothed medial axis (skeleton), widths
    measured by marching across the band from the axis, the axis extended to the band's ends, both sides widened by
    comp. Closed bands (rings) are sewn round. Each skeleton branch is its own element: its pull compensation comes
    from its own area (comp_mm(length x mean width)), not the merged component's. Returns [(zigzag mm, axis mm, comp)]."""
    m = comp_m.astype(np.uint8)
    h, w = m.shape
    dt = cv2.distanceTransform(m, cv2.DIST_L2, 5)
    wmax = float(dt.max())
    paths = sorted(A.trace_skeleton(skeletonize(m > 0)), key=len, reverse=True)
    out = []

    def inside(P):
        xi, yi = np.round(P[:, 0]).astype(int), np.round(P[:, 1]).astype(int)
        ok = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
        r = np.zeros(len(P), bool)
        r[ok] = m[yi[ok], xi[ok]] > 0
        return r

    for i, p in enumerate(paths):
        P = np.array([(x, y) for y, x in p], np.float64)
        if len(P) < max(3, 2 * wmax) and i > 0:
            continue  # skeleton spur
        loop = len(P) > 10 and np.linalg.norm(P[0] - P[-1]) <= 1.5
        P = smooth_poly(np.vstack([P[-6:], P, P[:6]]) if loop else P, max(1.0, 0.5 / s))
        if loop:
            P = P[6:-6]
            P = np.vstack([P, P[:1]])
        cum = arclen(P)
        if cum[-1] < 1:
            continue
        stp = row / s
        Q = at(P, cum, np.arange(0, cum[-1] + 1e-9, stp))
        if len(Q) < 2:
            continue
        T = np.gradient(Q, axis=0)
        T /= np.linalg.norm(T, axis=1, keepdims=True) + 1e-9
        if not loop:  # extend the axis to the band's ends (the skeleton stops ~half a width short)
            ext0, ext1 = [], []
            for k in range(1, int(2 * wmax / stp) + 3):
                q0 = Q[0] - T[0] * k * stp
                if not inside(q0[None])[0]:
                    break
                ext0.append(q0)
            for k in range(1, int(2 * wmax / stp) + 3):
                q1 = Q[-1] + T[-1] * k * stp
                if not inside(q1[None])[0]:
                    break
                ext1.append(q1)
            Q = np.vstack(ext0[::-1] + [Q] + ext1)
            T = np.vstack([np.repeat(T[:1], len(ext0), 0), T, np.repeat(T[-1:], len(ext1), 0)])
        N = np.stack([-T[:, 1], T[:, 0]], 1)
        steps = np.arange(0, 2 * wmax + 3, 0.5)
        hw = []
        for sg in (1, -1):
            ins = np.stack([inside(Q + sg * N * t) for t in steps], 1)
            first_out = np.argmin(np.concatenate([ins, np.zeros((len(Q), 1), bool)], 1), axis=1)
            hw.append(steps[np.maximum(first_out - 1, 0)] + 0.25)  # boundary lies between last-in and first-out
        keep = (hw[0] + hw[1]) * s >= 0.5
        Q, N, hl, hr = Q[keep], N[keep], hw[0][keep], hw[1][keep]
        if len(Q) < 2:
            continue
        cb = comp_mm(arclen(Q)[-1] * s * float(np.mean(hl + hr)) * s)
        Lp = Q + N * (hl[:, None] + cb / s)
        Rp = Q - N * (hr[:, None] + cb / s)
        z = np.array([Lp[j] if j % 2 == 0 else Rp[j] for j in range(len(Q))])
        out.append(((z + np.array(off) + 0.5) * s, (Q + np.array(off) + 0.5) * s, cb, float(np.mean(hl + hr)) * s))
    return out


def column_piece(z, axis, width):
    """Satin column chunk. Columns wider than 1.5 mm get a centre-walk underlay (2.5 mm stitches) out along the axis,
    then the satin back over it: entry and exit at the same end, either end."""
    if width <= 1.5 or arclen(axis)[-1] < 3.0:
        return piece(z, "satin", True)
    U = clean(subdivide(axis, 2.5), 1.0)
    a = inside_design(np.vstack([U, z[::-1]]))
    b = inside_design(np.vstack([U[::-1], z]))
    return dict(pts=a, tags=["underlay"] * len(U) + ["satin"] * len(z), rev=False, alt=b)


# --- routing ---------------------------------------------------------------------------------

def _ipx(p):
    return (np.asarray(p) * PPM).astype(np.int32)


def draw(cover, p):
    if len(p) >= 2:
        cv2.polylines(cover, [_ipx(p).reshape(-1, 1, 2)], False, 1, THREAD_PX)


def uncovered(cover, p):
    """mm of polyline p not covered by `cover`, measured exactly like stitchcore.metrics."""
    tot = 0.0
    for a, b in zip(p[:-1], p[1:]):
        (x0, y0), (x1, y1) = _ipx([a, b])
        bx0, by0 = max(0, min(x0, x1) - 1), max(0, min(y0, y1) - 1)
        bx1, by1 = max(x0, x1) + 2, max(y0, y1) + 2
        m = np.zeros((by1 - by0, bx1 - bx0), np.uint8)
        cv2.line(m, (x0 - bx0, y0 - by0), (x1 - bx0, y1 - by0), 1, 1)
        n = m.sum()
        if n:
            sub = cover[by0:by1, bx0:bx1]
            m = m[:sub.shape[0], :sub.shape[1]]
            tot += np.linalg.norm(b - a) * float((m & (1 - sub)).sum()) / n
    return tot


def travel_path(cover, a, b, soft=None):
    """Cheapest path over pixels covered later (cost 1) or, second best, already sewn in this colour (cost 3,
    spec D.3); bare fabric costs 60. Returns needle points after a (ending at b)."""
    d = np.linalg.norm(b - a)
    n = max(1, int(math.ceil(d / TRAVEL_MAX)))
    straight = a + (b - a) * (np.arange(1, n + 1) / n)[:, None]
    if uncovered(cover, np.vstack([a, straight])) <= 0.02 * d:
        return straight
    mg = max(3.0, 0.3 * d)
    x0, y0 = int(max(0, min(a[0], b[0]) - mg) * PPM), int(max(0, min(a[1], b[1]) - mg) * PPM)
    x1 = int(min(cover.shape[1] / PPM, max(a[0], b[0]) + mg) * PPM)
    y1 = int(min(cover.shape[0] / PPM, max(a[1], b[1]) + mg) * PPM)
    sub = cover[y0:y1, x0:x1]
    f = max(1, int(math.ceil(math.sqrt(sub.size / 250000))))
    cost = np.where(sub[::f, ::f] > 0, 1.0, 60.0)
    hide = cover
    if soft is not None:
        cost = np.where((cost > 1) & (soft[y0:y1, x0:x1][::f, ::f] > 0), 3.0, cost)
        hide = cover | soft
    ia, ib = _ipx(a), _ipx(b)
    st = (min((ia[1] - y0) // f, cost.shape[0] - 1), min((ia[0] - x0) // f, cost.shape[1] - 1))
    en = (min((ib[1] - y0) // f, cost.shape[0] - 1), min((ib[0] - x0) // f, cost.shape[1] - 1))
    path, _ = route_through_array(cost, st, en, fully_connected=True, geometric=True)
    P = (np.array(path)[:, ::-1] * f + [x0, y0] + 0.5) / PPM
    P[0], P[-1] = a, b
    # needle points: the farthest path point within TRAVEL_MAX whose chord stays covered
    out, i = [], 0
    cur = a
    while i < len(P) - 1:
        best = None
        for j in range(i + 1, len(P)):
            L = np.linalg.norm(P[j] - cur)
            if L > TRAVEL_MAX:
                break
            if L >= 1.5 and uncovered(hide, np.array([cur, P[j]])) < 0.05:
                best = j
        if best is None:
            j = i + 1
            while j < len(P) - 1 and np.linalg.norm(P[j + 1] - cur) <= TRAVEL_MAX:
                j += 1
            best = j
        cur, i = P[best], best
        out.append(cur)
    out[-1] = b
    return clean(np.vstack([a, out]), 1.0)[1:]


def subdivide(p, maxlen):
    out = [p[0]]
    for a, b in zip(p[:-1], p[1:]):
        n = max(1, int(math.ceil(np.linalg.norm(b - a) / maxlen)))
        out += [a + (b - a) * t for t in np.arange(1, n + 1) / n]
    return np.array(out)


BOUNDS = [1e9, 1e9]  # design size (mm), set in main: every needle point stays on the design


def inside_design(p):
    return np.clip(np.asarray(p, float), 0.0, [BOUNDS[0], BOUNDS[1]])


def piece(pts, tag, rev=True):
    """A chunk: fixed needle sequence with per-point tags; rev=True if it may be sewn backwards."""
    return dict(pts=inside_design(pts), tags=[tag] * len(pts), rev=rev)


def off_flow(P0, P1, field):
    """sin^2 of the angle between hop vectors P1-P0 and the strand field at their midpoints (0 = along the flow)."""
    if field is None:
        return np.zeros(len(P0))
    th, s_ = field
    M = ((P0 + P1) / 2 / s_).astype(int)
    g = th[np.clip(M[:, 1], 0, th.shape[0] - 1), np.clip(M[:, 0], 0, th.shape[1] - 1)]
    v = P1 - P0
    return np.sin(np.arctan2(v[:, 1], v[:, 0]) - g) ** 2


def strand_forest(strands, hop=1.5, far_hop=2.5, step=0.5, min_hop=1.0, phase2=True, stub=1.5, field=None):
    """Zhenyuan 2023 style: MST over strands, joined by visible hops of 1.0..hop mm (biased to tip-to-tip).
    Hop cost is d * (1 + 6 sin^2(phi)), phi = angle to the strand field: hops across the flow read as cross-hatched
    stubs (round 3: 45% of hop length was > 45 deg off the flow).
    Returns one networkx tree per connected component; nodes are (strand, arc position)."""
    n = len(strands)
    cums = [arclen(p) for p in strands]
    S, own, tp = [], [], []
    for k, (p, cum) in enumerate(zip(strands, cums)):
        t = np.append(np.arange(0, cum[-1], step), cum[-1])
        S.append(at(p, cum, t))
        own.append(np.full(len(t), k))
        tp.append(t)
    S, own, tp = np.vstack(S), np.concatenate(own), np.concatenate(tp)
    Ls = np.array([c[-1] for c in cums])
    pr = cKDTree(S).query_pairs(far_hop, output_type="ndarray")
    edges = []
    if len(pr):
        i, j = pr[:, 0], pr[:, 1]
        d = np.linalg.norm(S[i] - S[j], axis=1)
        endd = lambda q: np.minimum(tp[q], Ls[own[q]] - tp[q])
        isend = lambda q: endd(q) < 1e-6
        k = (own[i] != own[j]) & (d >= min_hop)  # tip-to-tip turns may be short (emit merges < 0.5 mm into the next stitch)
        i, j, d = i[k], j[k], d[k]
        dw = d * (1 + 6 * off_flow(S[i], S[j], field))  # field-weighted hop cost
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        # phase 1: tip-to-tip chains (greedy-edge: every strand end used once) -> no doubling inside a chain
        # an end may also join a point <= stub mm from the other strand's end: that stub becomes a short out-and-back
        # branch (doubles <= stub mm) instead of a whole chain hanging off the tree
        used_end = set()
        e1 = np.nonzero((endd(i) <= stub) & (endd(j) <= stub))[0]
        e1 = e1[np.argsort(dw[e1] + endd(i[e1]) + endd(j[e1]) + 10 * (d[e1] > hop))]  # tip-to-tip, 1.5 mm hops first
        for q in e1:
            ki, kj = int(own[i[q]]), int(own[j[q]])
            ei, ej = (ki, tp[i[q]] > Ls[ki] / 2), (kj, tp[j[q]] > Ls[kj] / 2)
            if ei in used_end or ej in used_end or find(ki) == find(kj):
                continue
            used_end |= {ei, ej}
            parent[find(ki)] = find(kj)
            edges.append((i[q], j[q]))
        # phase 2: join chains with body hops of 1.0..hop mm (these become out-and-back side branches)
        e2 = np.nonzero(d >= 1.0)[0] if phase2 else np.zeros(0, int)
        w = dw[e2] + 0.3 * (endd(i[e2]) + endd(j[e2])) + 10 * (d[e2] > hop)
        for q in e2[np.argsort(w)]:
            ki, kj = int(own[i[q]]), int(own[j[q]])
            if find(ki) != find(kj):
                parent[find(ki)] = find(kj)
                edges.append((i[q], j[q]))
    G = nx.Graph()
    knots = [{0.0, float(L)} for L in Ls]
    for ii, jj in edges:
        knots[own[ii]].add(float(tp[ii]))
        knots[own[jj]].add(float(tp[jj]))
    for k, kn in enumerate(knots):
        kn = sorted(kn)
        for t0, t1 in zip(kn[:-1], kn[1:]):
            G.add_edge((k, t0), (k, t1), kind="strand", length=t1 - t0)
        if len(kn) == 1:
            G.add_node((k, kn[0]))
    for ii, jj in edges:
        G.add_edge((int(own[ii]), float(tp[ii])), (int(own[jj]), float(tp[jj])), kind="hop",
                   length=float(np.linalg.norm(S[ii] - S[jj])))
    return [G.subgraph(c).copy() for c in nx.connected_components(G)]


def tour(T, strands, start, tag="fur"):
    """Ink/Stitch autoroute on a tree: walk the longest path from `start`, DFS into side branches; every branch
    edge is traversed twice, the FIRST time as underpath travel along the strand, the LAST time visible."""
    far = max(nx.single_source_dijkstra_path_length(T, start, weight="length").items(), key=lambda kv: kv[1])[0]
    main = nx.shortest_path(T, start, far, weight="length")
    H = T.copy()
    H.remove_edges_from(zip(main[:-1], main[1:]))
    trav = []
    for m_i, m_next in zip(main, main[1:] + [None]):
        for u, v, lab in nx.dfs_labeled_edges(H, source=m_i):
            if u != v and lab in ("forward", "reverse"):
                trav.append((u, v) if lab == "forward" else (v, u))
        if m_next is not None:
            trav.append((m_i, m_next))
    last = {}
    for idx, (u, v) in enumerate(trav):
        last[frozenset((u, v))] = idx
    cums = {}

    def pt(node):
        k, t = node
        if k not in cums:
            cums[k] = arclen(strands[k])
        return at(strands[k], cums[k], np.array([t]))[0]

    pts, tags = [pt(main[0])], [tag]
    for idx, (u, v) in enumerate(trav):
        if T.edges[u, v]["kind"] == "hop":
            pts.append(pt(v))
            tags.append("hop" if last[frozenset((u, v))] == idx else "travel")
            continue
        k, t0, t1 = u[0], u[1], v[1]
        p, cum = strands[k], cums.setdefault(k, arclen(strands[k]))
        inner = (cum > min(t0, t1) + 1e-6) & (cum < max(t0, t1) - 1e-6)
        mid = p[inner] if t1 > t0 else p[inner][::-1]
        seg = np.vstack([pt(u), mid, pt(v)]) if len(mid) else np.vstack([pt(u), pt(v)])
        if last[frozenset((u, v))] != idx:  # underpath: short travel stitches on the strand's own chords
            seg = subdivide(seg, TRAVEL_MAX)
            tg = "travel"
        else:
            tg = tag
        pts += list(seg[1:])
        tags += [tg] * (len(seg) - 1)
    return dict(pts=np.array(pts), tags=tags, rev=False)


def euler_tour(T, strands, start, npos, tag="fur", far_hop=4.0, field=None):
    """Strand tree -> one path with little doubling (route inspection / Chinese postman heuristic):
    1. odd-degree nodes are paired greedily by NEW visible hops (0.5..far_hop mm, closest first);
    2. the odd nodes left are paired by a T-join on the tree: an edge is doubled only when the subtree below it holds
       an odd number of them (the DFS tour doubled every side branch);
    3. an Euler path from `start` sews every edge; a doubled edge is travel the first time, visible the last time.
    Leaves `start` and the farthest odd node as the path ends."""
    M = nx.MultiGraph(T)
    oset = [n for n in M if M.degree(n) % 2 and n != start]
    if len(oset) > 1:
        P = np.array([npos[n] for n in oset])
        pr = cKDTree(P).query_pairs(far_hop, output_type="ndarray")
        if len(pr):
            dd = np.linalg.norm(P[pr[:, 0]] - P[pr[:, 1]], axis=1)
            sn2 = off_flow(P[pr[:, 0]], P[pr[:, 1]], field)
            used = set()
            for q in np.argsort(dd * (1 + 6 * sn2)):
                if sn2[q] > math.sin(math.radians(40)) ** 2 and dd[q] >= 1.0:
                    continue  # a cross-flow pairing hop: pair through the graph instead
                a, b = int(pr[q, 0]), int(pr[q, 1])
                if a in used or b in used or dd[q] < 0.5 or oset[a][0] == oset[b][0]:
                    continue
                if field is not None and dd[q] > 2.5:  # a longer hop must run with the strands, not across them
                    th, s_ = field
                    m_ = (P[a] + P[b]) / 2 / s_
                    g = th[min(th.shape[0] - 1, int(m_[1])), min(th.shape[1] - 1, int(m_[0]))]
                    v_ = P[b] - P[a]
                    if abs(math.cos(math.atan2(v_[1], v_[0]) - g)) < math.cos(math.radians(40)):
                        continue
                used |= {a, b}
                M.add_edge(oset[a], oset[b], kind="hop", length=float(dd[q]))
    # remaining odd nodes: pair each with the nearest other one through the graph (<= 12 mm), doubling that path
    rest = sorted(n for n in M if M.degree(n) % 2 and n != start)
    G1 = nx.Graph(M)
    dup = {}
    while len(rest) > 1:
        r = rest.pop(0)
        dist, path = nx.single_source_dijkstra(G1, r, cutoff=80.0, weight="length")
        cand = [n for n in rest if n in dist]
        if not cand:
            continue
        q = min(cand, key=lambda n: dist[n])
        rest.remove(q)
        for a_, b_ in zip(path[q][:-1], path[q][1:]):  # symmetric difference: a twice-used duplicate cancels
            e_ = frozenset((a_, b_))
            if dup.get(e_, 0) > 0:
                M.remove_edge(a_, b_)
                dup[e_] -= 1
            else:
                M.add_edge(a_, b_, **G1.edges[a_, b_])
                dup[e_] = dup.get(e_, 0) + 1
    tset = {n for n in M if M.degree(n) % 2}
    if DBG:
        print("EULER odd", len(oset), "left", len(tset), "strand_mm", round(sum(d["length"] for *_, d in T.edges(data=True) if d["kind"] == "strand")))
    pred = nx.dfs_predecessors(T, start)
    if tset:
        depth = nx.single_source_dijkstra_path_length(T, start, weight="length")
        if start in tset:  # the path may end at one other odd node: the farthest, like the old main path
            tset -= {start, max((n for n in tset if n != start), key=lambda n: depth.get(n, 0))}
        par = {n: n in tset for n in T}
        for n in reversed(list(nx.dfs_preorder_nodes(T, start))):
            if n in pred and par[n]:
                p = pred[n]
                par[p] = not par[p]
                M.add_edge(p, n, **T.edges[p, n])
    if DBG:
        dup = sum(d["length"] for *_, d in M.edges(data=True)) - sum(d["length"] for *_, d in T.edges(data=True))
        print("EULER2 strand", round(sum(d["length"] for *_, d in T.edges(data=True) if d["kind"] == "strand")),
              "added", round(dup), "T-join set", len(tset))
    trav = list(nx.eulerian_path(M, source=start, keys=True))
    last = {}
    for idx, (u, v, k) in enumerate(trav):
        last[frozenset((u, v))] = idx
    cums = {}

    def pt(node):
        k_, t = node
        if k_ not in cums:
            cums[k_] = arclen(strands[k_])
        return at(strands[k_], cums[k_], np.array([t]))[0]

    pts, tags = [pt(start)], [tag]
    for idx, (u, v, key) in enumerate(trav):
        e = M.edges[u, v, key]
        vis = last[frozenset((u, v))] == idx
        if e["kind"] == "hop":
            pts.append(pt(v))
            tags.append("hop" if vis else "travel")
            continue
        k_, t0, t1 = u[0], u[1], v[1]
        p, cum = strands[k_], cums.setdefault(k_, arclen(strands[k_]))
        inner = (cum > min(t0, t1) + 1e-6) & (cum < max(t0, t1) - 1e-6)
        mid = p[inner] if t1 > t0 else p[inner][::-1]
        seg = np.vstack([pt(u), mid, pt(v)]) if len(mid) else np.vstack([pt(u), pt(v)])
        if not vis:
            seg = subdivide(seg, TRAVEL_MAX)
        pts += list(seg[1:])
        tags += [tag if vis else "travel"] * (len(seg) - 1)
    return dict(pts=np.array(pts), tags=tags, rev=False)


def order_block(groups, pos):
    """Greedy over chunks: nearest start (or end if reversible). Fur groups are lists of trees built lazily so
    each tour starts at the strand end nearest to the needle."""
    seq = []
    items = [it for g in groups for it in g]
    while items:
        best = None
        for i, it in enumerate(items):
            if "tree" in it:
                ends = [nd for nd in it["tree"].nodes if it["tree"].degree(nd) <= 1] or list(it["tree"].nodes)
                P = np.array([it["npos"][nd] for nd in ends])
                dd = np.linalg.norm(P - pos, axis=1) if pos is not None else np.zeros(len(P))
                j = int(np.argmin(dd))
                cand = (dd[j], i, ends[j])
            else:
                cand = None
                for vi, P in enumerate([it["pts"]] + ([it["alt"]] if "alt" in it else [])):
                    ds = np.linalg.norm(P[0] - pos) if pos is not None else 0
                    de = np.linalg.norm(P[-1] - pos) if pos is not None and it["rev"] else np.inf
                    c_ = (min(ds, de), i, (vi, de < ds))
                    if cand is None or c_[0] < cand[0]:
                        cand = c_
            if best is None or cand[0] < best[0]:
                best = cand
        _, i, arg = best
        it = items.pop(i)
        if "tree" in it:
            ch = euler_tour(it["tree"], it["strands"], arg, it["npos"], it["tag"], field=it.get("field")) if EULER else \
                tour(it["tree"], it["strands"], arg, it["tag"])
        else:
            P = it["alt"] if arg[0] else it["pts"]
            ch = dict(pts=P[::-1] if arg[1] else P, tags=it["tags"][::-1] if arg[1] else it["tags"], rev=it["rev"],
                      ang=it.get("ang"))
        seq.append(ch)
        pos = ch["pts"][-1]
    return seq


def fur_items(strands, tag="fur", min_hop=0.5, field=None):
    strands = [inside_design(p) for p in strands]
    out = []
    for T in strand_forest(strands, min_hop=min_hop, field=field):
        npos = {nd: at(strands[nd[0]], arclen(strands[nd[0]]), np.array([nd[1]]))[0] for nd in T.nodes}
        out.append(dict(tree=T, strands=strands, npos=npos, tag=tag, field=field))
    return out


def along_next(p, a, hop, max_back=20.0):
    """Hop (1.0..hop mm, visible) from a onto the next chunk's own path, then travel back along that path to its
    start; the chunk is sewn right after and covers the travel. Returns [hop point, travel..., p[0]] or None."""
    cum = arclen(p)
    t = np.arange(0, min(cum[-1], max_back), 0.25)
    S = at(p, cum, t)
    d = np.linalg.norm(S - a, axis=1)
    ok = np.nonzero((d >= 1.0) & (d <= hop))[0]
    if not len(ok):
        return None
    k = ok[np.argmin(t[ok] + 0.5 * d[ok])]
    back = np.vstack([S[k], p[cum < t[k] - 1e-6][::-1]])
    return clean(subdivide(back, TRAVEL_MAX), 1.0) if len(back) > 1 else None


def along_rows(t, a, ang, cover, tol=20.0, field=None):
    """True when the parts of travel path t that later stitches do not hide run within tol degrees of the fill rows
    (angle `ang`) or of the strand field (`field` = (theta px, s)): such travel lies between same-colour threads."""
    P = np.vstack([a, t])
    bad = 0.0
    for p, q in zip(P[:-1], P[1:]):
        v = q - p
        L = float(np.linalg.norm(v))
        if L < 1e-6:
            continue
        u = uncovered(cover, np.array([p, q]))
        if u <= 0.05 * L:
            continue
        if ang is None:
            th, s_ = field
            m = (p + q) / 2 / s_
            g = th[min(th.shape[0] - 1, int(m[1])), min(th.shape[1] - 1, int(m[0]))]
        else:
            g = ang
        if abs(math.cos(math.atan2(v[1], v[0]) - g)) < math.cos(math.radians(tol)):
            bad += u
    return bad <= 0.05 * arclen(P)[-1]


def edge_ok(cover, edge, a, b, d, xing):
    """Travel along this colour's own fill edges (soft), allowed to cross early lines' corridors for <= 1.5 mm in
    total (a 0.4 mm same-colour dot on a line). Returns the path or None."""
    soft = edge | xing
    t = travel_path(cover, a, b, soft=soft)
    P = np.vstack([a, t])
    L = arclen(P)[-1]
    if uncovered(cover | soft, P) <= 0.08 * L and L <= 3 * d + 10 and L - uncovered(xing, P) <= 1.5:
        return t
    return None


def route(blocks, W, H, theta=None, s=None, budget_frac=0.015, xing=None):
    """Connectors between chunks, decided in reverse sewing order so `cover` holds exactly what is sewn later.
    A connector is travel if <= 10% of it lies outside later stitches. Otherwise, if it is >= 92% hidden by later
    stitches or by this colour's own stitches, it may still be travel while the total uncovered travel stays under
    budget_frac of all travel (cheapest first); everything else is jump + trim."""
    shape = (int(H * PPM) + 1, int(W * PPM) + 1)
    cover = np.zeros(shape, np.uint8)
    xing = np.zeros(shape, np.uint8) if xing is None else xing
    stats = dict(plain=0, along=0, travel=0, row_travel=0, edge_travel=0, same_colour_travel=0, trim=0, conn_travel_mm=0.0, conn_uncovered_mm=0.0)
    total_travel = sum(np.linalg.norm(q - p) for blk in blocks for ch in blk["seq"]
                       for p, q, tg in zip(ch["pts"][:-1], ch["pts"][1:], ch["tags"][1:]) if tg == "travel")
    soft_cands = []
    for blk in reversed(blocks):
        seq = blk["seq"]
        own = np.zeros(shape, np.uint8)
        for ch in seq:
            draw(own, ch["pts"])
        conns = [None] * len(seq)
        draw(cover, seq[-1]["pts"])
        for i in range(len(seq) - 2, -1, -1):
            a, b = seq[i]["pts"][-1], seq[i + 1]["pts"][0]
            d = np.linalg.norm(b - a)
            al = along_next(seq[i + 1]["pts"], a, max(2.5, blk["plain_max"])) if d > blk["plain_max"] else None
            if d <= blk["plain_max"]:
                kind, t = "plain", None
                draw(cover, np.array([a, b]))
            elif al is not None and uncovered(cover, al[1:]) <= 0.05 * arclen(al)[-1]:
                kind, t = "along", al
                stats["conn_travel_mm"] += arclen(al)[-1]
                stats["conn_uncovered_mm"] += uncovered(cover, al[1:])
                draw(cover, np.vstack([a, al]))
            else:
                t = travel_path(cover, a, b)
                L = arclen(np.vstack([a, t]))[-1]
                u = uncovered(cover, np.vstack([a, t]))
                kind = "travel" if u <= 0.1 * L and L <= 3 * d + 10 else "trim"
                if kind == "travel":
                    stats["conn_travel_mm"] += L
                    stats["conn_uncovered_mm"] += u
                    draw(cover, np.vstack([a, t]))
                else:
                    t2 = travel_path(cover, a, b, soft=own)
                    L2 = arclen(np.vstack([a, t2]))[-1]
                    h2 = uncovered(cover | own, np.vstack([a, t2]))
                    ang = seq[i + 1].get("ang") if seq[i + 1].get("ang") is not None else seq[i].get("ang")
                    if h2 <= 0.08 * L2 and L2 <= 3 * d + 10 and (ang is not None or theta is not None) and \
                            along_rows(t2, a, ang, cover, field=(theta, s)):
                        kind = "row_travel"  # runs between the same-colour fill rows, in their direction
                        stats["conn_travel_mm"] += L2
                        stats["conn_uncovered_mm"] += uncovered(cover, np.vstack([a, t2]))
                        draw(cover, np.vstack([a, t2]))
                        t = t2
                    elif (te := edge_ok(cover, blk["edge"] if blk.get("edge") is not None else np.zeros_like(cover),
                                        a, b, d, xing)) is not None:
                        # along the inside edge of this colour's own fills: reads as an edge run of the same thread
                        t = te
                        kind = "edge_travel"
                        stats["conn_travel_mm"] += arclen(np.vstack([a, t]))[-1]
                        stats["conn_uncovered_mm"] += uncovered(cover, np.vstack([a, t]))
                        draw(cover, np.vstack([a, t]))
                    elif h2 <= 0.08 * L2 and L2 <= 3 * d + 10:
                        soft_cands.append((uncovered(cover, np.vstack([a, t2])), L2, blk, i + 1, t2))
            if kind == "trim" and d <= 3.0:  # a 3 mm visible run beats tie-off + trim + tie-in
                kind, t = "plain", None
                draw(cover, np.array([a, b]))
            stats[kind] += 1
            if kind == "trim":
                if DBG:
                    print("TRIM", blk["color"], seq[i + 1]["tags"][0], np.round(a, 1), np.round(b, 1), round(float(d), 1),
                          len(seq[i]["pts"]), len(seq[i + 1]["pts"]))
                tk = "trim_before_" + seq[i + 1]["tags"][0]
                stats[tk] = stats.get(tk, 0) + 1
            conns[i + 1] = (kind, t)
            draw(cover, seq[i]["pts"])
        blk["conns"] = conns
    budget = budget_frac * (total_travel + stats["conn_travel_mm"]) - stats["conn_uncovered_mm"]
    for u, L, blk, i, t in sorted(soft_cands, key=lambda c: c[0]):
        if blk["conns"][i][0] != "trim":
            continue
        if u > budget:
            break
        # one connector may not lay more than SOFT_MAX mm of thread on show unless its visible parts run with the strand
        # field (<= 15 mm, reads as a stray hair); a 24.8 mm one crossed the cat's fur at 30 deg
        if u > SOFT_MAX and not (theta is not None and u <= 15.0 and
                                 along_rows(t, blk["seq"][i - 1]["pts"][-1], None, cover, tol=20.0, field=(theta, s))):
            continue
        budget -= u
        blk["conns"][i] = ("soft_travel", t)
        stats["trim"] -= 1
        stats["trim_before_" + blk["seq"][i]["tags"][0]] -= 1
        stats["same_colour_travel"] += 1
        stats["conn_travel_mm"] += L
        stats["conn_uncovered_mm"] += u
    if theta is not None:  # last resort before a trim (strand blocks): a visible strand on top of earlier embroidery
        before = np.zeros(shape, np.uint8)
        stats["strand_connector"] = 0
        for blk in blocks:
            for i, ch in enumerate(blk["seq"]):
                cn = blk["conns"][i]
                if cn is not None and cn[0] == "trim" and ch["tags"][0] == "fur" and i > 0:
                    a, b = blk["seq"][i - 1]["pts"][-1], ch["pts"][0]
                    d = float(np.linalg.norm(b - a))
                    mid = (a + b) / 2 / s
                    th = theta[min(theta.shape[0] - 1, int(mid[1])), min(theta.shape[1] - 1, int(mid[0]))]
                    ang = abs(math.cos(math.atan2(b[1] - a[1], b[0] - a[0]) - th))
                    if d <= 8.0 and ang >= math.cos(math.radians(30)) and uncovered(before, np.array([a, b])) <= 0.05 * d:
                        n = max(1, int(math.ceil(d / 4.0)))
                        blk["conns"][i] = ("strand", a + (b - a) * (np.arange(1, n + 1) / n)[:, None])
                        stats["trim"] -= 1
                        stats["trim_before_fur"] -= 1
                        stats["strand_connector"] += 1
                if blk["conns"][i] is not None and blk["conns"][i][0] in ("travel", "along", "strand", "row_travel", "edge_travel", "soft_travel"):
                    draw(before, np.vstack([blk["seq"][i - 1]["pts"][-1:], blk["conns"][i][1]]))
                draw(before, ch["pts"])
    return stats


TAG_MIN = {"fur": 1.0, "travel": 1.0, "hop": 1.0, "connector": 1.0}  # others (fill, satin, bean, lock): hard min 0.5 mm
LOCK = 1.0
SOFT_MAX = 4.0  # visible mm per same-colour travel connector (1.5 mm: +40 trims on 8 photos, 4 mm: +27)
DSEP = 0.4  # strand spacing = thread width (0.5 left 0.1 mm slits of fabric between parallel strands)
# strand islands merge below TEX_ISLAND mm2; same-colour gaps below CLOSE_MM are bridged; DETAIL_DE: ring contrast of a
# kept small detail (18 loses the cat eyes and saves only 5 sunflower trims)
TEX_ISLAND, CLOSE_MM, DETAIL_DE, BLOB_DE, BLOB_MAX = 60.0, 4.0, 15.0, 15.0, 8  # 25 / 2.5 (less posterised): trims 57 -> 97 on 8 photos
FEATHER_MM, SHADE_DE, SPILL_MM = 3.0, 35.0, 3.0  # strands run on up to 3 mm into neighbouring darker shades within dE 35;
# sparse spill strands up to 3 mm into them where the photo leans towards the lighter shade (round 3: was 2/25/3;
# a 5 mm spill made sparse separate strand trees: +10 trims on 6 photos)


def emit(blocks, W, H, threads):
    """Machine commands. Each run starts with a tie-in (0.7 mm forward-back) and ends with a tie-off before every
    trim, colour change and the end. Needle points closer than the tag's minimum to the previous one are skipped."""
    d = sc.Design(W, H, threads)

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
            elif cn[0] == "strand":
                for q in cn[1]:
                    if np.linalg.norm(q - d._pos()) >= 0.5:
                        d.stitch(*q, tag="fur", max_len=FUR_MAX)
            elif cn[0] in ("travel", "along", "row_travel", "edge_travel", "soft_travel"):
                for j, q in enumerate(cn[1]):
                    if np.linalg.norm(q - d._pos()) < 0.5:
                        continue  # hard minimum; the next point is sewn from here
                    # same-colour connectors over sewn thread and the 'along' hop are visible: 'connector', not 'travel'
                    tg_ = "connector" if (cn[0] == "along" and j == 0) or cn[0] in ("row_travel", "edge_travel", "soft_travel") else "travel"
                    d.stitch(*q, tag=tg_, max_len=TRAVEL_MAX)
            elif np.linalg.norm(p[0] - d._pos()) >= 0.5:  # plain connector: visible, short
                d.stitch(*p[0], tag="connector", max_len=TRAVEL_MAX)
            for q, tg in zip(p[1:], tags[1:]):
                if np.linalg.norm(q - d._pos()) < TAG_MIN.get(tg, 0.5):
                    continue  # too short: the next stitch starts from here instead
                d.stitch(*q, tag=tg, max_len=TRAVEL_MAX if tg in ("travel", "underlay") else FUR_MAX)
        tie_off()
    # what the DST will hold: needle points on the 0.1 mm grid; stitches that rounding makes < 0.5 mm are dropped
    # (a zero-length anchor stitch right after a jump stays)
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


# --- pipeline --------------------------------------------------------------------------------------

def comp_stats(cm, s, lab, mask):
    """Per connected component (crop): width (2 x max inscribed radius), area, ring contrast dE76 (mean Lab of the
    component vs a 1 mm ring around it inside the subject), elongation area/width^2."""
    dt = cv2.distanceTransform(np.pad(cm, 1).astype(np.uint8), cv2.DIST_L2, 5)
    width = 2 * float(dt.max()) * s
    area = float(cm.sum()) * s * s
    return width, area, area / max(width, 1e-6) ** 2


def ring_de(cm, box, s, lab, mask, rpx):
    x0, y0, x1, y1 = box
    H, W = mask.shape
    X0, Y0, X1, Y1 = max(0, x0 - rpx), max(0, y0 - rpx), min(W, x1 + rpx), min(H, y1 + rpx)
    big = np.zeros((Y1 - Y0, X1 - X0), np.uint8)
    big[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = cm
    ring = (cv2.dilate(big, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rpx + 1, 2 * rpx + 1))) > 0) & (big == 0)
    ring &= mask[Y0:Y1, X0:X1]
    if ring.sum() < 3:
        return 0.0, ring, (X0, Y0)
    sub = lab[Y0:Y1, X0:X1]
    return float(A.de76(sub[big > 0].mean(0), sub[ring].mean(0))), ring, (X0, Y0)


COH_STRANDS = 0.45  # fine-scale coherence: fur/hair/feathers 0.5-0.75, skin/petals/wings/blur 0.15-0.4


def area_kind(flat, band, coh, synthetic):
    """Flat art: band -> satin column, flat -> tatami, else strands. Photos: directional texture -> strands; everything
    else (skin, petals, smooth gradients) -> 'smooth' guided fill; bands still become satin columns."""
    if synthetic:
        return ("band" if band else "fill") if flat else "strands"
    if band:
        return "band"
    return "strands" if coh >= COH_STRANDS else "smooth"


def mode_filter(lbl, n, k=5):
    """Categorical 5x5 majority filter (medianBlur on label indices would invent labels between two others)."""
    votes = np.stack([cv2.boxFilter((lbl == i).astype(np.float32), -1, (k, k), normalize=False) for i in range(n)])
    return np.argmax(votes, 0).astype(np.uint8)


def build_regions(lab, mask, cols, s, hp2, log, flat_thr=1.0, synthetic=True, coh=None):
    """Quantise to the palette, then split into technique classes by generic features (SPEC 'Scope: ANY image'):
    line (<= 1.2 mm wide, >= 3 mm long, contrasts with both sides) -> bean on top, inpainted underneath;
    small islands merged unless high-contrast; then per component: blob (compact, <= 60 mm2, ring dE >= 20),
    band (flat, 1.2..7 mm wide, elongated) -> satin column, fill (flat) -> tatami, strands (textured)."""
    h, w = mask.shape
    fc = np.array(cols, np.float32)
    blur = cv2.GaussianBlur(lab, (0, 0), max(0.6, 0.08 / s))
    lbl = np.argmin(np.linalg.norm(blur[:, :, None, :] - fc[None, None], axis=-1), axis=2).astype(np.uint8)
    lbl = mode_filter(lbl, len(cols))
    lbl[~mask] = 255
    rpx = max(2, int(round(1.0 / s)))
    lines, line_px = [], np.zeros((h, w), bool)
    line_lbl = np.full((h, w), 255, np.uint8)
    for ci in range(len(cols)):
        n, cl, st, _ = cv2.connectedComponentsWithStats((lbl == ci).astype(np.uint8), connectivity=8)
        for i in range(1, n):
            x0, y0, bw, bh = st[i, :4]
            if st[i, cv2.CC_STAT_AREA] * s * s < 0.6 or max(bw, bh) * s < 3.0:
                continue
            cm = (cl[y0:y0 + bh, x0:x0 + bw] == i)
            width, area, elong = comp_stats(cm, s, lab, mask)
            if width > 1.2:
                continue
            sk = skeletonize(cm)
            if sk.sum() * s < 3.0:
                continue
            # contrast with both sides, and not an anti-aliasing sliver whose colour lies between its neighbours
            X0, Y0, X1, Y1 = max(0, x0 - rpx), max(0, y0 - rpx), min(w, x0 + bw + rpx), min(h, y0 + bh + rpx)
            big = np.zeros((Y1 - Y0, X1 - X0), np.uint8)
            big[y0 - Y0:y0 - Y0 + bh, x0 - X0:x0 - X0 + bw] = cm
            ring = (cv2.dilate(big, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rpx + 1,) * 2)) > 0) & (big == 0)
            rl = lbl[Y0:Y1, X0:X1][ring]
            if (rl != ci).sum() < 5:
                continue
            if not synthetic and math.sqrt(float(np.median(hp2[Y0:Y1, X0:X1][ring]))) >= flat_thr:
                continue  # a thin streak inside texture (fur, feathers) is part of the strand fill, not a line
            # neighbours: region colours around it; unstitched background counts as one more neighbour colour
            nbc = {}
            for v in np.unique(rl[rl != ci]):
                sel = rl == v
                if sel.sum() >= 0.15 * (rl != ci).sum():
                    nbc[int(v)] = (sel.sum(), lab[Y0:Y1, X0:X1][ring][sel].mean(0) if v == 255 else fc[v])
            C = lab[y0:y0 + bh, x0:x0 + bw][cm].mean(0)
            nbl = sorted(nbc.values(), key=lambda t: -t[0])
            if not nbl or min(float(A.de76(C, c_)) for _, c_ in nbl) < 15:
                continue
            if len(nbl) >= 2:
                p_, q_ = nbl[0][1], nbl[1][1]
                if A.de76(C, p_) + A.de76(C, q_) < 1.2 * A.de76(p_, q_):
                    continue
            line_px[y0:y0 + bh, x0:x0 + bw] |= cm
            line_lbl[y0:y0 + bh, x0:x0 + bw][cm] = ci
            for path in A.trace_skeleton(sk):
                if len(path) * s >= 1.0:
                    q = np.array([(x + x0, y + y0) for y, x in path], np.float64)
                    lines.append((ci, smooth_poly(q, max(1.0, 0.3 / s)), np.median(lab[y0:y0 + bh, x0:x0 + bw][cm], 0)))
    # Islands merge into the nearest bigger region: < 8 mm2 in flat art, < TEX_ISLAND mm2 in photos and texture
    # (fewer islands = fewer trims). Exempt: high-contrast details (>= 0.8 mm2, ring dE >= 20) that are ISOLATED, i.e. fewer
    # than 2 other such candidates of the same colour within 6 mm (eye parts stay; seeds, droplets, speckles are texture).
    keep = np.zeros((h, w), bool)
    for ci in range(len(cols)):
        n, cl, st, cen = cv2.connectedComponentsWithStats((lbl == ci).astype(np.uint8), connectivity=8)
        ok = np.zeros(n, bool)
        areas = st[:, cv2.CC_STAT_AREA] * s * s
        cand, cde = [], {}
        for i in range(1, n):
            x0, y0, bw, bh = st[i, :4]
            if areas[i] < 0.3:
                continue
            cm = (cl[y0:y0 + bh, x0:x0 + bw] == i).astype(np.uint8)
            if areas[i] >= TEX_ISLAND:
                ok[i] = True
                continue
            width = 2 * float(cv2.distanceTransform(np.pad(cm, 1), cv2.DIST_L2, 5).max()) * s
            if width <= 1.2 or areas[i] < 0.8:
                # sliver or speck: noise unless it is a tiny high-contrast detail (a catchlight)
                if ring_de(cm, (x0, y0, x0 + bw, y0 + bh), s, lab, mask, rpx)[0] >= 30:
                    cand.append(i)
                continue
            textured = math.sqrt(float(np.median(hp2[y0:y0 + bh, x0:x0 + bw][cm > 0]))) >= flat_thr
            ok[i] = areas[i] >= (TEX_ISLAND if textured or not synthetic else 8.0)
            if not ok[i] and (de_i := ring_de(cm, (x0, y0, x0 + bw, y0 + bh), s, lab, mask, rpx)[0]) >= DETAIL_DE:
                cand.append(i)
                cde[i] = de_i
        if cand:
            P = cen[cand] * s
            dd = np.linalg.norm(P[:, None] - P[None], axis=-1)
            for k, i in enumerate(cand):  # isolated, or strong contrast (a pupil next to dark fur spots)
                ok[i] = int(np.sum(dd[k] < 6.0)) - 1 < 2 or cde.get(i, 30.0) >= 30
        keep |= ok[cl] & ~line_px
    # line pixels, slivers and small islands take the nearest kept label, or background: what lies under a line is
    # sewn whole (the line goes on top), a line crossing a background gap leaves the gap unstitched
    keep |= (lbl == 255) & ~line_px
    _, (iy, ix) = ndi.distance_transform_edt(~keep, return_indices=True)
    lbl = np.where(mask, lbl[iy, ix], 255).astype(np.uint8)
    # classify the final components; demoted blobs (texture speckles, over budget) melt into their surroundings and
    # the components are classified again
    for pass_ in range(2):
        comps = []
        for ci in range(len(cols)):
            n, cl, st, _ = cv2.connectedComponentsWithStats((lbl == ci).astype(np.uint8), connectivity=8)
            for i in range(1, n):
                x0, y0, bw, bh = st[i, :4]
                cm = (cl[y0:y0 + bh, x0:x0 + bw] == i)
                width, area, elong = comp_stats(cm, s, lab, mask)
                # flat = low high-pass energy inside (eroded 0.4 mm so anti-aliased edges do not count)
                er = cv2.erode(cm.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(2, int(0.6 / s)))
                hpr = math.sqrt(float(np.median(hp2[y0:y0 + bh, x0:x0 + bw][er > 0 if er.any() else cm])))
                flat = hpr < flat_thr
                ch_ = float(np.median(coh[y0:y0 + bh, x0:x0 + bw][cm])) if coh is not None else 1.0
                if DBG and area > 40:
                    print(f"COMP c{ci} area={area:.0f} hp={hpr:.2f} coh={ch_:.2f} w={width:.1f}")
                kind = None
                if area <= 80:
                    de, _, _ = ring_de(cm.astype(np.uint8), (x0, y0, x0 + bw, y0 + bh), s, lab, mask, rpx)
                    hi_c = de >= 30  # strong contrast: catchlights, pupils, dots may be tiny or slit-shaped
                    if DBG:
                        fh_ = ndi.binary_fill_holes(cm)
                        print(f"SMALL p{pass_} c{ci} at=({(x0 + bw / 2) * s:.0f},{(y0 + bh / 2) * s:.0f}) area={area:.1f} de={de:.0f} "
                              f"el={elong:.1f} w={width:.1f}")
                    if de >= BLOB_DE and width >= (0.6 if hi_c else 1.0):
                        # compactness of the convex hull: an iris cut by its pupil (crescent) is round as a whole
                        fh = ndi.binary_fill_holes(cm)
                        hm = np.zeros(cm.shape, np.uint8)
                        cv2.fillPoly(hm, [cv2.convexHull(np.argwhere(fh)[:, ::-1].astype(np.int32))], 1)
                        wh = 2 * float(cv2.distanceTransform(np.pad(hm, 1), cv2.DIST_L2, 5).max()) * s
                        el_h = hm.sum() * s * s / max(wh, 1e-6) ** 2
                        if el_h <= (5.0 if hi_c else 3.0) and fh.sum() >= 0.6 * hm.sum():
                            kind = "blob"
                if kind is None:
                    band = 1.2 < width <= 7.0 and elong >= 2.5 and hpr < 0.5 * flat_thr
                    kind = area_kind(flat, band, ch_, synthetic)
                    if not synthetic and kind != "band" and area < TEX_ISLAND and pass_ == 0:
                        kind = "demoted"  # a small photo island kept only as a detail candidate melts into its neighbour
                comps.append(dict(ci=ci, kind=kind, box=(x0, y0, bw, bh), m=cm, area=area, width=width, hp=round(hpr, 2), coh=ch_,
                                  de=de if kind == "blob" else 0.0,
                                  flat=flat, c=((x0 + bw / 2) * s, (y0 + bh / 2) * s)))
        # a blob is a detail only when isolated: >= 2 other SAME-colour blobs within 6 mm make it texture (seeds, speckles);
        # other colours nearby are normal for a detail (iris, pupil, catchlight, rim nest)
        bl = [c for c in comps if c["kind"] == "blob"]

        def inside(c, o, pad=0.5):  # c's centre within o's box: a nest (pupil in iris, catchlight in pupil, eye-spot rings)
            x0, y0, bw, bh = o["box"]
            return x0 * s - pad <= c["c"][0] <= (x0 + bw) * s + pad and y0 * s - pad <= c["c"][1] <= (y0 + bh) * s + pad
        for c in bl:
            c["nested"] = any(o is not c and o["ci"] != c["ci"] and (inside(c, o) or inside(o, c)) for o in bl)
        for c in bl:
            near_ = sum(1 for o in bl if o is not c and o["ci"] == c["ci"] and math.dist(o["c"], c["c"]) < 6.0)
            if near_ >= 2 and not c["nested"]:
                c["kind"] = "demoted"
        # trims budget: every detail costs about one trim, keep the most salient (contrast x size); nested parts are
        # sewn in one go with their nest and count half (a subject-scaled budget, 1 per 400 mm2, cost 10-20 trims)
        bmax = BLOB_MAX
        bl = sorted([c for c in comps if c["kind"] == "blob"], key=lambda c: -c["de"] * math.sqrt(c["area"]))
        used = 0.0
        for c in bl:
            used += 0.5 if c.get("nested") else 1.0
            if used > bmax:
                c["kind"] = "demoted"
        dem = [c for c in comps if c["kind"] == "demoted"]
        if not dem or pass_ == 1:
            for c in dem:
                c["kind"] = area_kind(c["flat"], False, c["coh"], synthetic)
            break
        gone = np.zeros((h, w), bool)
        for c in dem:
            x0, y0, bw, bh = c["box"]
            gone[y0:y0 + bh, x0:x0 + bw] |= c["m"]
        _, (iy, ix) = ndi.distance_transform_edt(gone, return_indices=True)
        lbl = np.where(mask, lbl[iy, ix], 255).astype(np.uint8)
    cnt = {}
    for c in comps:
        cnt[c["kind"]] = cnt.get(c["kind"], 0) + 1
    log("regions:", cnt, f"{len(lines)} line pieces from colour components")
    return lbl, comps, lines, line_lbl


CONNECTIVE = ("travel", "connector", "hop", "lock")


def extra_metrics(segs, H, W, theta, s, mk):
    """Honest visibility metrics (round 3): fabric_show_strict draws only real stitches (no hop/connector/travel/lock);
    visible_connective_mm = hop/connector/travel length not covered by any later stitch, and its longest contiguous
    run; hop_offflow_share = hop mm > 45 deg off the direction field / fur mm; stack_p90."""
    shp = (int(H * PPM) + 1, int(W * PPM) + 1)
    cov = np.zeros(shp, np.uint8)
    later = np.zeros(shp, np.uint8)
    stack = np.zeros(shp, np.uint16)
    vis, run, best, conn = 0.0, 0.0, 0.0, 0.0
    tot = {"fur": 0.0, "off": 0.0}
    for x0, y0, x1, y1, _, tag, _ in reversed(segs):
        L = math.dist((x0, y0), (x1, y1))
        p0, p1 = (int(x0 * PPM), int(y0 * PPM)), (int(x1 * PPM), int(y1 * PPM))
        if tag in CONNECTIVE[:3] and L > 0:
            u = uncovered(later, np.array([[x0, y0], [x1, y1]]))
            conn += L
            vis += u
            run = run + u if u > 0.5 * L else 0.0
            best = max(best, run)
        elif tag not in CONNECTIVE:
            run = 0.0
            cv2.line(cov, p0, p1, 1, THREAD_PX)
        cv2.line(later, p0, p1, 1, THREAD_PX)
        m_, (ox, oy) = sc._line_box(x0, y0, x1, y1, PPM, THREAD_PX, *shp)
        stack[oy:oy + m_.shape[0], ox:ox + m_.shape[1]] += m_
        if tag == "fur":
            tot["fur"] += L
        if tag == "hop" and L > 0:
            g = theta[min(theta.shape[0] - 1, int((y0 + y1) / 2 / s)), min(theta.shape[1] - 1, int((x0 + x1) / 2 / s))]
            if abs(math.cos(math.atan2(y1 - y0, x1 - x0) - g)) < math.cos(math.radians(45)):
                tot["off"] += L
    st = stack[stack > 0]
    return dict(fabric_show_strict=round(float(1 - cov[mk].mean()), 4) if mk.any() else 0.0,
                visible_connective_mm=round(vis, 1), connective_mm=round(conn, 1), max_visible_run_mm=round(best, 1),
                hop_offflow_share=round(tot["off"] / max(tot["fur"], 1e-9), 4),
                stack_p90=int(np.percentile(st, 90)) if len(st) else 0, hotspot_px=int((stack >= 12).sum()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--width-mm", type=float, default=120)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    t0 = time.time()
    rng = np.random.default_rng(args.seed)
    cv2.setRNGSeed(args.seed)
    log = lambda *a: print(f"[{time.time() - t0:6.1f}s]", *a, flush=True)

    img = cv2.imread(args.image)
    h, w = img.shape[:2]
    s = args.width_mm / w
    W, H = args.width_mm, h * s
    BOUNDS[:] = [W, H]
    mask, minfo = A.subject_mask(img, args.width_mm)
    # strand field smoothed in mm (6 px was ~0.8 mm on a 900 px photo: strands at 3-4 angles in a 5 mm patch)
    theta, coh = A.direction_field(img, s, sigma=max(6.0, 1.2 / s), blur=max(5.0, 1.0 / s))
    lab = A.lab_of(img)
    hp2 = A.highpass2(lab, s)
    if minfo["bg_colours"] and not minfo["whole_image"] and not minfo["synthetic"]:
        # photo halo: background-coloured pixels on the subject's rim (blur, anti-aliasing) are not stitched
        rim = mask & (cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5) * s <= 1.5)
        near_bg = np.min([np.linalg.norm(lab - np.float32(c), axis=2) for c in minfo["bg_colours"]], 0) < 12.0
        mask = mask & ~(rim & near_bg)
    log("analysis:", minfo, f"subject {mask.mean():.2f} of the image")

    cols, ktable, K, extra = A.palette(lab, mask, seed=args.seed, s=None if minfo["synthetic"] else s)  # flat art: no detail colours
    if minfo["synthetic"] and minfo["bg_colours"]:
        # flat art: anti-aliased rims and enclosed gaps in the background colour are fabric, never a thread
        bgc = np.array(minfo["bg_colours"], np.float32)
        drop = [i for i, c in enumerate(cols) if A.de76(c, bgc).min() < 12]
        if drop:
            fc = np.array(cols, np.float32)
            near = np.argmin(np.linalg.norm(cv2.GaussianBlur(lab, (0, 0), 0.6)[:, :, None, :] - fc[None, None], axis=-1), axis=2)
            mask = mask & ~np.isin(near, drop)
            cols = [c for i, c in enumerate(cols) if i not in drop]
    labs = [list(map(float, c)) for c in cols]
    names = [f"c{i + 1}" for i in range(len(labs))]
    # photos carry sensor/JPEG noise, flat art none: a photo region counts as flat (tatami) only when nearly noise-free
    coh_f = A.direction_field(img, s, sigma=max(1.5, 0.8 / s))[1]  # fine-scale coherence: directional texture vs smooth
    lbl, comps, comp_lines, line_lbl = build_regions(lab, mask, cols, s, hp2, log, coh=coh_f, flat_thr=1.0 if minfo["synthetic"] else 0.5,
                                                     synthetic=minfo["synthetic"])

    # thin lines found as ridges in photos (whiskers, lashes, antennae): coloured by the median Lab along them
    ridge = A.find_lines(img, mask, s, theta, coh)
    blur = cv2.GaussianBlur(lab, (0, 0), 0.6)
    def line_thread(c, j):
        """Thread for a line of own colour c (snapped label j): j when close, else an existing/new line thread."""
        d = A.de76(c, np.array(labs))
        if d[j] <= 12:
            return j
        k = int(np.argmin(d))
        if d[k] <= (12 if k < len(cols) else 15) or len(labs) >= 14:
            return k
        labs.append(list(map(float, c)))
        names.append(f"line{len(labs)}")
        return len(labs) - 1

    # component lines take their own (unblurred) colour, not the label of the blurred image (orange rays on yellow)
    line_list = [(line_thread(c_, ci), q, "component") for ci, q, c_ in comp_lines]
    comp_lines = [(ci, q) for ci, q, _ in comp_lines]
    covered = np.zeros(mask.shape, np.uint8)
    for _, q in comp_lines:
        cv2.polylines(covered, [q.astype(np.int32).reshape(-1, 1, 2)], False, 1, max(3, int(1.0 / s)))
    Lb = cv2.GaussianBlur(lab[..., 0], (0, 0), max(1.0, 0.15 / s))
    pend = []
    for q, pol, con in sorted(ridge, key=lambda r: -arclen(r[0])[-1] * r[2]):
        xi = np.clip(q[:, 0].astype(int), 0, w - 1)
        yi = np.clip(q[:, 1].astype(int), 0, h - 1)
        if covered[yi, xi].mean() > 0.5:
            continue
        cv2.polylines(covered, [q.astype(np.int32).reshape(-1, 1, 2)], False, 1, max(3, int(1.0 / s)))
        # line colour: per sample the extreme pixel within +-1 px (brightest for a bright line, darkest for a dark
        # one), so a 1-2 px whisker is not averaged into the fur under it; p90 (bright) / p10 (dark) along the line
        cq = arclen(q)
        P = at(q, cq, np.linspace(0, cq[-1], 24))
        nb = np.stack([lab[np.clip(P[:, 1].astype(int) + dy, 0, h - 1), np.clip(P[:, 0].astype(int) + dx, 0, w - 1)]
                       for dy in (-1, 0, 1) for dx in (-1, 0, 1)], 1)  # (24, 9, 3)
        pick = np.argmax(nb[..., 0], 1) if pol == "bright" else np.argmin(nb[..., 0], 1)
        ext = nb[np.arange(len(P)), pick]
        c = ext[np.argsort(ext[:, 0])[int(0.9 * (len(ext) - 1)) if pol == "bright" else int(0.1 * (len(ext) - 1))]]
        T = np.gradient(P, axis=0)
        T /= np.linalg.norm(T, axis=1, keepdims=True) + 1e-9
        Nn = np.stack([-T[:, 1], T[:, 0]], 1) * (0.6 / s)
        fl = [Lb[np.clip((P + sg * Nn)[:, 1].astype(int), 0, h - 1), np.clip((P + sg * Nn)[:, 0].astype(int), 0, w - 1)]
              for sg in (1, -1)]
        pend.append((smooth_poly(q, max(1.0, 0.3 / s)), pol, c, float(np.median(np.concatenate(fl))), cq[-1] * s))
    # thread by polarity and contrast, not nearest dE (white whiskers on dark fur were sewn mid-grey): among threads
    # >= 15 L brighter (darker) than the flanks, the nearest in a*b* within dE 10; else a new line thread when its
    # lines total >= 30 mm, else the nearest new line thread of that polarity, else the polarity pick or dropped
    def by_pol(c, pol, fL, pool):
        ok = [k for k in pool if (labs[k][0] >= fL + 15 if pol == "bright" else labs[k][0] <= fL - 15)]
        if not ok:
            return None
        return min(ok, key=lambda k: math.hypot(labs[k][1] - c[1], labs[k][2] - c[2]) + 0.3 * abs(labs[k][0] - c[0]))
    newc = []
    for q, pol, c, fL, Lmm in pend:
        k = by_pol(c, pol, fL, range(len(labs)))
        if k is not None and A.de76(c, labs[k]) <= 10:  # looser: whiskers spread over 3 area threads, 12 trims
            line_list.append((k, q, pol))
            continue
        g = next((g for g in newc if g["pol"] == pol and A.de76(g["c"], c) < 15), None)
        if g is None:
            newc.append(g := dict(pol=pol, c=c, items=[], mm=0.0))
        g["items"].append((q, fL, k))
        g["mm"] += Lmm
    made = {}  # polarity -> new line threads
    for g in sorted(newc, key=lambda g: -g["mm"]):
        if g["mm"] >= 30 and len(labs) < 14:
            labs.append(list(map(float, g["c"])))
            names.append(f"line{len(labs)}")
            made.setdefault(g["pol"], []).append(len(labs) - 1)
            line_list += [(len(labs) - 1, q, g["pol"]) for q, _, _ in g["items"]]
        elif made.get(g["pol"]):  # a few short lines join the nearest line thread of their polarity (one block)
            k2 = min(made[g["pol"]], key=lambda t: A.de76(g["c"], labs[t]))
            line_list += [(k2, q, g["pol"]) for q, _, _ in g["items"]]
        else:
            line_list += [(k, q, g["pol"]) for q, fL, k in g["items"] if k is not None]
    # one thread per polarity when a line thread exists: faint whiskers (p90 L 55-74 after blur) join the white one,
    # so all whiskers are one block sewn last (they were spread over 3 area threads: 13 trims, half buried)
    def more(k2, k, pol):
        return labs[k2][0] >= labs[k][0] if pol == "bright" else labs[k2][0] <= labs[k][0]
    line_list = [((made[src][0] if src in made and more(made[src][0], k, src) else k), q, src) for k, q, src in line_list]
    # photos: a line-only thread is a colour change, worth it only when it carries >= 30 mm of line (macaw had 6
    # threads for 288 mm); shorter ones go to the nearest other thread; unused line threads are removed
    lmm = {}
    for k, q, _ in line_list:
        lmm[k] = lmm.get(k, 0.0) + arclen(q)[-1] * s
    weak = {k for k in range(len(cols), len(labs)) if lmm.get(k, 0.0) < 30 and not minfo["synthetic"]}  # flat-art lines are exact
    strong = [k for k in range(len(labs)) if k not in weak]
    line_list = [((min(strong, key=lambda t: A.de76(labs[k], labs[t])) if k in weak else k), q, src) for k, q, src in line_list]
    used = set(range(len(cols))) | {k for k, _, _ in line_list}
    remap = {k: i for i, k in enumerate(sorted(used))}
    labs, names = [labs[k] for k in sorted(used)], [names[k] for k in sorted(used)]
    line_list = [(remap[k], q, src) for k, q, src in line_list]
    if DBG:
        print("LINEDBG", [(names[k], src if src == "component" else src[:1], round(arclen(q)[-1] * s, 1)) for k, q, src in line_list],
              [(g["pol"], np.round(g["c"], 0).tolist(), round(g["mm"], 1)) for g in newc], [np.round(c, 0).tolist() for c in labs])
    log(f"lines: {len(comp_lines)} from colour components, {len(line_list) - len(comp_lines)} ridges kept of {len(ridge)}")
    threads = [sc.Thread(A.lab2rgb(c), n) for c, n in zip(labs, names)]
    log(f"palette: K={K} (smallest K>=3 with mean dE76<=6, or elbow; table {ktable}), +{extra} outlier colours, "
        f"{len(cols)} region colours, {len(threads)} threads")

    # --- line layering ---------------------------------------------------------------------------------------
    # A line colour whose lines lie (>= 75% of their length) on fill/strand regions is sewn FIRST and those regions
    # leave a corridor for it: its connectors then travel under the later fills (few trims) and nothing covers it.
    # Lines over satin bands/blobs (diagonals across rings) would cut them up: those colours are sewn LAST, on top.
    rth = max(2, int(round(0.45 / s)))
    for j, q, src_ in line_list:
        tmp = np.zeros(mask.shape, np.uint8)
        cv2.polylines(tmp, [q.astype(np.int32).reshape(-1, 1, 2)], False, 1, rth)
        if src_ != "component":
            line_lbl[(tmp > 0) & (line_lbl == 255)] = j
        else:  # its pixels carry the thread it is sewn in (it may be a line thread, not its region label)
            near_line = cv2.dilate(tmp, np.ones((5, 5), np.uint8)) > 0
            line_lbl[near_line & (line_lbl != 255)] = j
    kind_map = np.zeros(mask.shape, np.uint8)  # 1 = band/blob
    for c in comps:
        if c["kind"] in ("band", "blob"):
            x0, y0, bw, bh = c["box"]
            kind_map[y0:y0 + bh, x0:x0 + bw][c["m"]] = 1
    on_detail = {}
    for j, q, _ in line_list:
        P = at(q, arclen(q), np.linspace(0, arclen(q)[-1], max(2, int(arclen(q)[-1]))))
        v = kind_map[np.clip(P[:, 1].astype(int), 0, h - 1), np.clip(P[:, 0].astype(int), 0, w - 1)]
        a_ = on_detail.setdefault(j, [0, 0])
        a_[0] += int(v.sum())
        a_[1] += len(v)
    # a line colour that crosses a satin band or detail anywhere (> 1 mm) goes on top: cutting a corridor through a
    # band would chop it into pieces (shapes rings); bands and blobs never get a corridor
    # round 3: in photos every line is sewn ON TOP, after the area colours (corridors left fabric trenches and fills
    # still covered the lines).
    # Flat art only: a line colour whose pieces lie far apart (> 2 gaps over 3 mm in a nearest-neighbour chain: rays,
    # grass ticks) would cost one trim per piece on top; it keeps the corridor (sewn first, connectors under the fill).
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
    early = {j for j, (a_, b_) in on_detail.items() if a_ * s <= 1.0 and minfo["synthetic"] and far_gaps(j) > 2}
    corridor = cv2.dilate(np.isin(line_lbl, list(early)).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    for c in comps:
        if c["kind"] in ("band", "blob"):
            continue
        x0, y0, bw, bh = c["box"]
        c["m"] = c["m"] & ~corridor[y0:y0 + bh, x0:x0 + bw]
    log(f"line colours sewn first (corridor): {sorted(names[j] for j in early)}, "
        f"on top: {sorted(names[j] for j in set(on_detail) - early)}")

    # --- elements per colour ---------------------------------------------------------------------------------
    zone = {"strands": np.zeros(mask.shape, bool), "smooth": np.zeros(mask.shape, bool)}
    detail = np.zeros(mask.shape, np.uint8)
    for c in comps:
        x0, y0, bw, bh = c["box"]
        if c["kind"] in zone:
            zone[c["kind"]][y0:y0 + bh, x0:x0 + bw] |= c["m"]
        elif c["kind"] == "blob":
            detail[y0:y0 + bh, x0:x0 + bw] |= c["m"]
    # small blob (< 4 mm2) thread by polarity: a bright detail (catchlight) takes the thread nearest its p90-L colour, a dark one its
    # p10, not the blurred label mean (the cat catchlight came out mid-grey). Details inside a blob's convex hull that
    # the label map lost (a slit pupil merged into the dark rim, an eye-spot centre): hull pixels outside the blob,
    # quantised on the UNBLURRED image; parts >= 0.3 mm2 with dE >= 20 to the blob become satins in their own colour.
    fcols = np.array(cols, np.float32)
    rpx_ = max(2, int(round(1.0 / s)))
    nested_parts = []
    for c in comps:
        if c["kind"] != "blob":
            continue
        x0, y0, bw, bh = c["box"]
        sub = lab[y0:y0 + bh, x0:x0 + bw]
        px_ = sub[c["m"]]
        _, ring_, (X0, Y0) = ring_de(c["m"].astype(np.uint8), (x0, y0, x0 + bw, y0 + bh), s, lab, mask, rpx_)
        if ring_.sum() >= 3 and len(px_) >= 3 and c["area"] < 4.0:  # small dots only: a blue iris on white fur stays blue
            rL = float(lab[Y0:Y0 + ring_.shape[0], X0:X0 + ring_.shape[1]][ring_][:, 0].mean())
            o_ = np.argsort(px_[:, 0])
            tgt = px_[o_[int(0.9 * (len(o_) - 1)) if px_[:, 0].mean() > rL else int(0.1 * (len(o_) - 1))]]
            c["ci"] = int(np.argmin(A.de76(tgt, fcols)))
        fh = ndi.binary_fill_holes(c["m"])
        hm = np.zeros(c["m"].shape, np.uint8)
        cv2.fillPoly(hm, [cv2.convexHull(np.argwhere(fh)[:, ::-1].astype(np.int32))], 1)
        other = (hm > 0) & ~c["m"] & mask[y0:y0 + bh, x0:x0 + bw]
        if not other.any():
            continue
        q_ = np.argmin(np.linalg.norm(sub[:, :, None, :] - fcols[None, None], axis=-1), axis=2)
        best = None  # one part per blob (each costs about a trim): the most salient, dE >= 30, >= 0.5 mm2
        for j in np.unique(q_[other]):
            dj = float(A.de76(fcols[j], fcols[c["ci"]]))
            if dj < 30:
                continue
            n_, cl_, st_, _ = cv2.connectedComponentsWithStats((other & (q_ == j)).astype(np.uint8), connectivity=8)
            for i in range(1, n_):
                a_ = st_[i, cv2.CC_STAT_AREA] * s * s
                if a_ >= 0.5 and (best is None or dj * math.sqrt(a_) > best[0]):
                    best = (dj * math.sqrt(a_), int(j), cl_ == i)
        if best is not None:
            nested_parts.append((best[1], best[2], (x0, y0)))
            detail[y0:y0 + bh, x0:x0 + bw] |= best[2]
    # strands never run over a detail (pupil, catchlight, dot): it stays visible, sewn on top or before
    detail = cv2.dilate(detail, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=max(1, int(round(0.2 / s)))) > 0
    # smooth areas (skin, petals) follow a field smoothed over ~6 mm (guided fill), not every wrinkle
    c2, s2 = np.cos(2 * theta).astype(np.float32), np.sin(2 * theta).astype(np.float32)
    theta_sm = 0.5 * np.arctan2(cv2.GaussianBlur(s2, (0, 0), 6.0 / s), cv2.GaussianBlur(c2, (0, 0), 6.0 / s))
    # soft membership: how far a pixel of label L leans towards colour ci (projection of its Lab on cL -> ci)
    blur_l = cv2.GaussianBlur(lab, (0, 0), 0.5 / s)
    lbl_c = np.array(cols, np.float32)[np.minimum(lbl, len(cols) - 1)]
    per = {ci: dict(area=[], lines=[], area_mm2=0.0, line_mm=0.0) for ci in range(len(labs))}
    comp_log, kinds, edge_px = [], {}, {}
    feather_px = int(round(FEATHER_MM / s))
    close_px = int(round(CLOSE_MM / s))
    ell = lambda r: cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    cnts = {}
    for zname, zm in zone.items():
        th_z, (lo, hi) = (theta, (2.5, 5.0)) if zname == "strands" else (theta_sm, (3.0, 4.2))
        zm = zm & ~detail
        for ci in range(len(cols)):
            core = (lbl == ci) & zm
            if not core.any():
                continue
            core = (cv2.morphologyEx(core.astype(np.uint8), cv2.MORPH_CLOSE, ell(close_px)) > 0) & zm
            n, cl, st, _ = cv2.connectedComponentsWithStats(core.astype(np.uint8), connectivity=8)
            keep = np.zeros(n, bool)
            keep[1:] = st[1:, cv2.CC_STAT_AREA] * s * s >= 4.0
            core = keep[cl]
            if not core.any():
                continue
            # long-short edge: strands run on (randomly 0..FEATHER_MM) into neighbouring DARKER shades (sewn earlier, so
            # these strands lie on top); never into a contrasting colour, so dark features are not buried
            nb = [cj for cj in range(len(cols)) if cj != ci and A.de76(cols[ci], cols[cj]) <= SHADE_DE
                  and labs[cj][0] < labs[ci][0]]
            under = np.isin(lbl, nb) & (zone["strands"] | zone["smooth"]) & ~detail
            near_ = cv2.dilate(core.astype(np.uint8), ell(feather_px)) > 0
            allow = core | (near_ & under)
            cnt = cnts.setdefault(ci, np.zeros(mask.shape, np.uint8))
            lines = streamlines(core, allow, th_z, s, DSEP, rng, feather=FEATHER_MM, cnt=cnt)
            # interleaving: sparse strands seeded in the darker neighbour where the pixel leans towards ci
            if nb:
                v = np.float32(cols[ci]) - lbl_c
                t = np.clip(np.sum((blur_l - lbl_c) * v, -1) / (np.sum(v * v, -1) + 1e-6), 0, 1)
                sp = under & (cv2.dilate(core.astype(np.uint8), ell(int(round(SPILL_MM / s)))) > 0) & ~core & (t > 0.1)
                spk = sp & (rng.random(sp.shape) < 1.6 * t)
                if spk.sum() * s * s > 2.0:
                    lines += streamlines(sp, sp | allow, th_z, s, 0.9, rng, feather=0.6, min_len=1.5, gap_fill=False,
                                         seeds=spk, cnt=cnt)
            groups = {}
            _, (ny, nx_) = ndi.distance_transform_edt(~core, return_indices=True)
            for p in lines:
                px, py = np.minimum((p[len(p) // 2] / s).astype(int), [w - 1, h - 1])
                groups.setdefault(int(cl[ny[py, px], nx_[py, px]]), []).append(p)
            for gid, ps in groups.items():
                area = float(st[gid, cv2.CC_STAT_AREA]) * s * s if gid > 0 else 0.0
                c = comp_mm(area)
                comp_log.append(dict(element=f"{names[ci]}#{zname[:2]}{gid}", type=zname, area_mm2=round(area, 1), comp_mm=round(c, 3)))
                per[ci]["area"] += fur_items([run_stitches(extend(p, c), rng, lo, hi) for p in ps], "fur", 1.0, (th_z, s))
                per[ci]["area_mm2"] += area
            kinds[zname] = kinds.get(zname, 0) + len(groups)
            log(f"{zname} {names[ci]}: {len(lines)} streamlines in {len(groups)} islands")
    for k, c in enumerate(comps):
        if c["kind"] in zone:
            continue
        ci, cm, (x0, y0, bw, bh) = c["ci"], c["m"], c["box"]
        cp = comp_mm(c["area"])
        kind = c["kind"]
        holes = ndi.binary_fill_holes(cm).sum() > cm.sum() + 2
        ys, xs = np.nonzero(cm)
        if len(xs) < 4 or c["area"] < 0.3:
            continue
        ev, evec = np.linalg.eigh(np.cov(np.stack([xs, ys]).astype(float)) + np.eye(2) * 1e-6)
        major = math.atan2(evec[1, 1], evec[0, 1])
        circ = 4 * math.pi * c["area"] / max(1e-6, (cv2.arcLength(cv2.findContours(cm.astype(np.uint8), cv2.RETR_EXTERNAL,
                                                                    cv2.CHAIN_APPROX_NONE)[0][0], True) * s) ** 2)
        if kind == "blob":
            fh = ndi.binary_fill_holes(cm).astype(np.uint8)
            circ = 4 * math.pi * fh.sum() * s * s / max(1e-6, (cv2.arcLength(cv2.findContours(
                fh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0][0], True) * s) ** 2)
            if c["area"] >= 6 or holes:  # rings follow any outline; a satin across a hole/notch would bury it
                ps_ = concentric(cm, s, cp, rng, off=(x0, y0))
                tech = "concentric"
                for p in ps_[1:]:
                    if len(p) >= 2:
                        per[ci]["area"].append(piece(p, "fill", True))
                p = ps_[0] if ps_ else None
            else:
                p = satin(cm, s, major + math.pi / 2, cp, minw=0.8, off=(x0, y0))
                tech = "satin"
            if p is not None and len(p) >= 2:
                per[ci]["area"].append(piece(clean(p, 0.5), "satin" if tech == "satin" else "fill", True))
        elif kind == "band":
            tech = "satin_column"
            cols_ = satin_column(cm, s, cp, off=(x0, y0))
            for z, ax, cb, wd in cols_:
                if len(z) >= 2:
                    # underlay makes a column enter and leave at the same end: only for a single-branch column, so
                    # chained branches (ring arcs, stripes into a circle) still run end to end without trims
                    per[ci]["area"].append(column_piece(z, ax, wd) if len(cols_) == 1 else piece(z, "satin", True))
                    comp_log.append(dict(element=f"{names[ci]}#{k}b", type="satin_branch", area_mm2=round(arclen(ax)[-1] * wd, 1),
                                         comp_mm=round(cb, 3)))
        else:
            tech = "tatami"
            (_, _), (rw, rh), ra = cv2.minAreaRect(np.stack([xs, ys], 1).astype(np.float32))
            ang = math.radians(ra if rw >= rh else ra + 90)
            er_ = cv2.erode(cm.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=max(1, int(round(0.6 / s))))
            edge_px.setdefault(ci, np.zeros(mask.shape, bool))[y0:y0 + bh, x0:x0 + bw] |= cm & (er_ == 0)
            for R in tatami(cm, s, ang, cp, off=(x0, y0), stop=corridor[y0:y0 + bh, x0:x0 + bw]):
                per[ci]["area"].append(fill_piece(R, ang))
        per[ci]["area_mm2"] += c["area"]
        kinds[tech] = kinds.get(tech, 0) + 1
        if tech != "satin_column":  # columns log one entry per branch (its own comp) above
            comp_log.append(dict(element=f"{names[ci]}#{k}", type=tech, area_mm2=round(c["area"], 1), comp_mm=round(cp, 3)))
    dist_in = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
    for j, pm, (x0, y0) in nested_parts:
        ys, xs = np.nonzero(pm)
        ev, evec = np.linalg.eigh(np.cov(np.stack([xs, ys]).astype(float)) + np.eye(2) * 1e-6)
        cp = comp_mm(pm.sum() * s * s)
        p = satin(pm, s, math.atan2(evec[1, 1], evec[0, 1]) + math.pi / 2, cp, minw=0.8, off=(x0, y0))
        if p is not None and len(p) >= 2:
            per[j]["area"].append(piece(clean(p, 0.5), "satin", True))
            kinds["nested_satin"] = kinds.get("nested_satin", 0) + 1
            comp_log.append(dict(element=f"{names[j]}#nest", type="satin", area_mm2=round(pm.sum() * s * s, 1), comp_mm=round(cp, 3)))
    for j, q, src_ in line_list:
        qm = q * s + s / 2
        L = arclen(qm)[-1]
        if L < 1.5:
            continue
        if src_ != "component":  # ridge line (whisker, lash, stem): root = the end deeper inside the subject
            d_in = [dist_in[min(h - 1, max(0, int(qq[1]))), min(w - 1, max(0, int(qq[0])))] for qq in (q[0], q[-1])]
            qm = qm if d_in[0] >= d_in[1] else qm[::-1]
        per[j]["lines"].append(piece(bean(qm, 3 if src_ == "component" else 4), "bean", True))
        per[j]["line_mm"] += L
        kinds["bean"] = kinds.get("bean", 0) + 1
    log("elements:", kinds)

    # sewing order: area colours dark -> light (strand layering), then colours that are mostly lines (on top)
    # flat art: big (background-like) fills first, enclosed objects later, so each object's pull compensation lands on
    # the earlier fill and connectors of the big fills can run under the objects
    order = sorted([ci for ci in per if per[ci]["area"] or per[ci]["lines"]],
                   key=lambda ci: (1 if per[ci]["area"] else 0 if ci in early else 2,  # only line-only threads move
                                   -per[ci]["area_mm2"] if minfo["synthetic"] else labs[ci][0]))
    blocks = []
    for ci in order:
        groups = [g for g in (per[ci]["area"], per[ci]["lines"]) if g]
        only_lines = not per[ci]["area"]
        blocks.append(dict(color=ci, groups=groups, plain_max=3.0 if only_lines else 1.5, in_order=True,
                           edge=cv2.resize(edge_px[ci].astype(np.uint8), (int(W * PPM) + 1, int(H * PPM) + 1),
                                           interpolation=cv2.INTER_NEAREST) if ci in edge_px else None))
    log("elements built")

    pos = None
    for blk in blocks:
        if blk.get("in_order"):  # groups sewn one after another (whiskers must be last)
            blk["seq"] = []
            for g in blk["groups"]:
                blk["seq"] += order_block([g], blk["seq"][-1]["pts"][-1] if blk["seq"] else pos)
        else:
            blk["seq"] = order_block(blk["groups"], pos)
        pos = blk["seq"][-1]["pts"][-1] if blk["seq"] else pos
    blocks = [b for b in blocks if b["seq"]]
    rstats = route(blocks, W, H, theta, s, xing=cv2.resize(corridor.astype(np.uint8), (int(W * PPM) + 1, int(H * PPM) + 1),
                                                           interpolation=cv2.INTER_NEAREST))
    log("routing:", {k: round(v, 1) for k, v in rstats.items()})
    design = emit(blocks, W, H, threads)

    # self-checks for what stitchcore.metrics does not test
    cc = [c.color for c in design.cmds if c.op == sc.COLOR_CHANGE]
    assert len(cc) == len(set(cc)), f"a colour is sewn in more than one block: {cc}"
    ops = [c.op for c in design.cmds]
    assert not any(a == b == sc.JUMP for a, b in zip(ops, ops[1:])), "consecutive jumps"

    m = sc.metrics(design)
    # same stack measure as stitchcore.metrics, on subsets: what makes the pile-up
    def stack_p99(keep):
        st = np.zeros((int(H * PPM) + 1, int(W * PPM) + 1), np.uint16)
        for x0, y0, x1, y1, col, tag, _ in sc.segments(design):
            if keep(col, tag):
                m_, (ox, oy) = sc._line_box(x0, y0, x1, y1, PPM, THREAD_PX, *st.shape)
                st[oy:oy + m_.shape[0], ox:ox + m_.shape[1]] += m_
        return int(np.percentile(st[st > 0], 99)) if st.any() else 0

    segs = list(sc.segments(design))
    m["stack_p99_breakdown"] = dict(
        one_strand_colour=max([stack_p99(lambda c, t, ci=ci: c == ci and t == "fur") for ci in range(len(labs))] or [0]),
        all_strands=stack_p99(lambda c, t: t == "fur"), strands_and_hops=stack_p99(lambda c, t: t in ("fur", "hop")),
        without_travel=stack_p99(lambda c, t: t != "travel"))
    by_tag = {}
    for x0, y0, x1, y1, _, tag, _ in segs:
        by_tag[tag] = by_tag.get(tag, 0.0) + math.dist((x0, y0), (x1, y1))
    m["thread_mm_by_tag"] = {k: round(v, 1) for k, v in sorted(by_tag.items())}
    m["fur_visible_mm"] = round(by_tag.get("fur", 0.0), 1)
    m["travel_share"] = round(by_tag.get("travel", 0.0) / max(1e-9, sum(by_tag.values())), 3)
    hops = [math.dist((x0, y0), (x1, y1)) for x0, y0, x1, y1, _, tag, _ in segs if tag == "hop"]
    m["visible_hops"] = dict(count=len(hops), total_mm=round(sum(hops), 1), over_1_5mm=int(sum(h > 1.5 for h in hops)))
    # fabric showing inside the subject (eroded 0.7 mm): every non-travel stitch drawn 0.4 mm wide
    cov = np.zeros((int(H * PPM) + 1, int(W * PPM) + 1), np.uint8)
    for x0, y0, x1, y1, _, tag, _ in segs:
        if tag != "travel":
            cv2.line(cov, (int(x0 * PPM), int(y0 * PPM)), (int(x1 * PPM), int(y1 * PPM)), 1, THREAD_PX)
    mk = cv2.resize(mask.astype(np.uint8), (cov.shape[1], cov.shape[0]), interpolation=cv2.INTER_NEAREST)
    mk = cv2.erode(mk, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))) > 0
    m["fabric_show"] = round(float(1 - cov[mk].mean()), 4) if mk.any() else 0.0
    m.update(extra_metrics(segs, H, W, theta, s, mk))
    out = args.out
    sc.render(design, out + "_render.png")
    sc.render(design, out + "_debug.png", debug=True)
    sc.write_emb_svg(design, out + ".emb.svg", name=out.split("/")[-1])
    rend = cv2.imread(out + "_render.png")
    photo = cv2.resize(img, (rend.shape[1], rend.shape[0]), interpolation=cv2.INTER_AREA)
    cv2.imwrite(out + "_compare.png", np.hstack([photo, rend]))

    def crop(name, cx, cy, size):
        x0, y0 = float(np.clip(cx - size / 2, 0, W - size)), float(np.clip(cy - size / 2, 0, H - size))
        sub = sc.Design(size, size, threads, [sc.Cmd(c.x - x0, c.y - y0, c.op, c.color, c.tag) for c in design.cmds])
        sc.render(sub, out + f"_crop_{name}.png", ppm=30)
        r = cv2.imread(out + f"_crop_{name}.png")
        ph = img[int(y0 / s):int((y0 + size) / s), int(x0 / s):int((x0 + size) / s)]
        cv2.imwrite(out + f"_crop_{name}.png", np.hstack([cv2.resize(ph, (r.shape[1], r.shape[0]),
                                                                    interpolation=cv2.INTER_CUBIC), r]))

    blobs = [c for c in comps if c["kind"] == "blob"]
    if blobs:
        bmax = max(blobs, key=lambda c: c["area"])
        x0, y0, bw, bh = bmax["box"]
        crop("detail", (x0 + bw / 2) * s, (y0 + bh / 2) * s, 14.0)
    if line_list:
        q = max(line_list, key=lambda t: arclen(t[1])[-1])[1] * s
        crop("lines", *((q.min(0) + q.max(0)) / 2), 24.0)
    ys, xs = np.nonzero(mask)
    crop("fill", xs.mean() * s, ys.mean() * s, 16.0)

    m.update(palette=dict(k=K, outlier_colours=extra, region_colours=len(cols), k_table=ktable,
                          rule="smallest K in 3..10 with mean dE76 <= 6 or elbow (next K < 8% better), + clusters of pixels > 14 dE from every "
                               "centre, merge dE < 5; line colours added when dE > 10",
                          threads=[dict(name=t.name, rgb="#%02X%02X%02X" % t.rgb) for t in threads]),
             pull_compensation=comp_log, elements=kinds, mask=minfo,
             routing={k: round(v, 1) for k, v in rstats.items()},
             connector_uncovered_ratio=round(rstats["conn_uncovered_mm"] / max(rstats["conn_travel_mm"], 1e-9), 3),
             lines=len(line_list), runtime_s=round(time.time() - t0, 1))
    json.dump(m, open(out + "_metrics.json", "w"), indent=1)
    assert m["too_long"] == 0, m["too_long"]
    print(json.dumps({k: v for k, v in m.items() if k not in ("pull_compensation",)}, indent=1))


if __name__ == "__main__":
    main()
