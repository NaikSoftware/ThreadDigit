#!/usr/bin/env python3
"""Error-driven stroke placement (painterly / Hertzmann-style) for photos; flat art goes to base/generate.py.

python gen.py samples/man.jpg --width-mm 120 --out approaches/strokes/out/man

A simulated flat render (threads 0.4 mm, colours composited in sewing order dark -> light, fabric where bare) is
compared with the photo through the evaluator's own blur (mask-normalised Gaussian, Lab). Short flow-aligned strokes
are placed one by one where they reduce the blurred error most; each stroke picks the thread and the sub-interval of
its traced path with the best gain; colour islands that cost more trims than they buy are pruned and refilled.
Each colour is then chained into one run: connectors travel where a later colour, or a not-yet-sewn stroke of the
same colour, will cover them, else over a similar visible shade; a trim only between unreachable islands.
Machine commands come from base generate.emit (tie-in/off, 0.5 mm minimum, DST grid). See NOTES.md.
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
from scipy.spatial import cKDTree
from skimage.graph import route_through_array

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.normpath(os.path.join(HERE, "..", "..", "base"))
sys.path.insert(0, BASE)  # base/ first: the spike root has its own generate/analysis/stitchcore
import analysis as A  # noqa: E402
import generate as G  # noqa: E402
import stitchcore as sc  # noqa: E402

_orig_color = sc.Design.color


def _color_cached(self, idx):  # Design._color() rescans the command list on every stitch: O(n^2) in big blocks
    _orig_color(self, idx)
    self._cur = idx
    return self


sc.Design.color = _color_cached
sc.Design._color = lambda self: getattr(self, "_cur", None)
FABRIC = [(236, 232, 224)]  # stitchcore.render / eval_fidelity fabric; --fabric-rgb changes it (dark fabric)
P = float(os.environ.get("CANVAS_PPM", "7.5"))  # canvas px per mm
TH = {5.0: 1, 7.5: 2, 10.0: 3}.get(P, 2)  # cv2 thickness whose drawn width is closest to 0.4 mm (2 -> 3 px, 3 -> 5 px)
W_MM = 0.4  # thread width
FAMILY_DE = float(os.environ.get("FAMILY_DE", "8"))  # stroke colours: within this dE of the best match to the blurred photo
SIM_DE = float(os.environ.get("SIM_DE", "10"))  # a connector over a visible colour this close to its own thread barely shows
EDGE_DE = float(os.environ.get("EDGE_DE", "6"))  # at strong edges
EDGE_HI = float(os.environ.get("EDGE_HI", "20"))  # in smooth zones
EDGE_GRAD = float(os.environ.get("EDGE_GRAD", "8"))  # dE/mm at which a pixel counts as a full edge
PAL_DE, PAL_OUT = float(os.environ.get("PAL_DE", "6")), float(os.environ.get("PAL_OUT", "14"))
VIS_MM = 2.0  # mm a connector may show on a contrasting colour (beats tie-off + trim + tie-in); 3 mm as last resort
LINES = os.environ.get("LINES", "1") == "1"
LINE_TOL = float(os.environ.get("LINE_TOL", "3000"))
GROW = os.environ.get("GROW", "1") == "1"
MIN_COLOUR_MM = 40.0
SEED_ERR = 2.0  # seeds where blurred error (dE at 1 mm + |dL| at 0.6 mm) is below this are skipped
SOFT_MAX_MM = float(os.environ.get("SOFT_MAX_MM", "99"))  # similar-shade mm one connector may show
SOFT_COST = 4.0  # routing cost of a pixel where a connector shows on a similar shade (hidden = 1, contrasting = 30)
NEAR_MM = 1.0  # a stroke farther than this from its colour's hide region starts a new island
ISLAND = float(os.environ.get("ISLAND", "2e6"))  # gain units a new island must pay (about one trim)


def lab_rgb(rgb):
    return A.lab_of(np.uint8([[rgb[::-1]]]))[0, 0]


class Canvas:
    """Flat-render simulator + incremental blurred residual (render - photo) and its adjoint."""

    def __init__(self, photo_lab, m, pal_lab, cap, s1=1.0, s06=0.6, lam=float(os.environ.get("LAM", "0.5"))):
        self.H, self.W = m.shape
        self.m = m.astype(np.float32)
        self.K = len(pal_lab)
        self.C = np.vstack([pal_lab, lab_rgb(FABRIC[0])[None]]).astype(np.float32)  # index K = fabric
        self.cnt = np.zeros((self.K, self.H, self.W), np.uint8)
        self.tot = np.zeros((self.H, self.W), np.uint8)
        self.top = np.full((self.H, self.W), -1, np.int16)  # -1 = fabric (C[-1]); else highest colour index present
        self.V = np.broadcast_to(self.C[self.K], (self.H, self.W, 3)).copy()
        self.cap = cap
        self.near = np.full((self.H, self.W), -1, np.int16)  # max colour index sewn within NEAR_MM (top >= k nearby)
        self.sg = [s1 * P, s06 * P]
        self.lam = lam
        self.pad = int(math.ceil(6 * self.sg[0])) + 2
        self.Gm = [np.maximum(cv2.GaussianBlur(self.m, (0, 0), s, borderType=cv2.BORDER_CONSTANT), 1e-3) for s in self.sg]
        D = (self.V - photo_lab) * self.m[..., None]
        self.r1 = self._b(D, 0) / self.Gm[0][..., None]
        self.q1 = self._b(self.m[..., None] * self.r1 / self.Gm[0][..., None], 0)
        self.pb = self._b(photo_lab * self.m[..., None], 0) / self.Gm[0][..., None]  # blurred photo (shade family)
        p4 = cv2.GaussianBlur(photo_lab, (0, 0), 0.4 * P)
        dk = np.linalg.norm(p4[None] - self.C[:, None, None], axis=-1)  # K+1 (fabric last), H, W
        # stroke stop: tight only at real edges (Lab gradient at 0.4 mm), loose in smooth zones so shades still mix
        gr = np.sqrt(sum(cv2.Sobel(p4[..., c], cv2.CV_32F, 1, 0) ** 2 + cv2.Sobel(p4[..., c], cv2.CV_32F, 0, 1) ** 2
                         for c in range(3))) / 8 * P  # dE per mm
        thr = EDGE_HI - (EDGE_HI - EDGE_DE) * np.clip(gr / EDGE_GRAD, 0, 1)
        self.edge = (dk[:self.K] - dk.min(0)[None]) > thr[None]
        self.p4 = p4  # colour k is far worse than the best thread here: stop strokes
        self.r6 = self._b(D[..., 0], 1) / self.Gm[1]
        self.q6 = self._b(self.m * self.r6 / self.Gm[1], 1)
        w = W_MM * P
        self.a1 = w * w / (2 * math.sqrt(math.pi) * self.sg[0])
        self.a6 = w * w / (2 * math.sqrt(math.pi) * self.sg[1])
        self.wpx = w

    def _b(self, x, i):
        return cv2.GaussianBlur(x, (0, 0), self.sg[i], borderType=cv2.BORDER_CONSTANT)

    def hide(self, k, sim=True):
        """Pixels where a colour-k connector does not show: k or a later colour on top, or a visible colour
        (thread or fabric) within SIM_DE of thread k."""
        ok = np.linalg.norm(self.C - self.C[k], axis=1) <= (SIM_DE if sim else -1)  # index -1 = fabric
        ok[k:self.K] = True
        return ok[self.top]

    def de_mean(self):
        mk = self.m > 0
        return float(np.linalg.norm(self.r1[mk], axis=1).mean())

    def gains(self, xi, yi):
        """Per-sample gain (K x n) of putting each colour on path pixels (xi, yi)."""
        top, V = self.top[yi, xi], self.V[yi, xi]
        d = (self.C[:self.K, None, :] - V[None]) * (np.arange(self.K)[:, None] > top[None])[..., None]  # K,n,3
        lin = -2 * self.wpx * (np.einsum("knc,nc->kn", d, self.q1[yi, xi]) + self.lam * d[..., 0] * self.q6[yi, xi][None])
        quad = self.a1 * np.einsum("knc,knc->kn", d, d) + self.lam * self.a6 * d[..., 0] ** 2
        return lin - quad

    def apply(self, pts_px, k, sign=1):
        """Draw needle polyline pts_px (canvas px) in colour k (sign=-1 removes it); update residuals locally."""
        x0 = max(0, int(pts_px[:, 0].min()) - self.pad)
        y0 = max(0, int(pts_px[:, 1].min()) - self.pad)
        x1 = min(self.W, int(pts_px[:, 0].max()) + self.pad + 1)
        y1 = min(self.H, int(pts_px[:, 1].max()) + self.pad + 1)
        sm = np.zeros((y1 - y0, x1 - x0), np.uint8)
        q = np.round((pts_px - [x0, y0]) * 16).astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(sm, [q], False, 1, TH, cv2.LINE_8, shift=4)
        sm = sm > 0
        win = (slice(y0, y1), slice(x0, x1))
        if sign > 0:
            nm = np.zeros_like(sm, dtype=np.uint8)
            cv2.polylines(nm, [q], False, 1, int(round((2 * NEAR_MM + W_MM) * P)), cv2.LINE_8, shift=4)
            nr = self.near[win]
            nr[nm > 0] = np.maximum(nr[nm > 0], k)
        cnt = self.cnt[k][win]
        if sign > 0:
            cnt[sm] = np.minimum(cnt[sm].astype(int) + 1, 255)
            self.tot[win][sm] += 1
        else:
            cnt[sm] = np.maximum(cnt[sm].astype(int) - 1, 0)
            self.tot[win][sm] -= 1
        oldV = self.V[win].copy()
        top = self.top[win]
        if sign > 0:
            top[sm] = np.maximum(top[sm], k)
        else:  # recompute the topmost colour present
            sub = self.cnt[:, y0:y1, x0:x1][:, sm] > 0
            any_ = sub.any(0)
            topk = self.K - 1 - np.argmax(sub[::-1], 0)
            top[sm] = np.where(any_, topk, -1)
        self.V[win][sm] = self.C[top[sm]]
        mw = self.m[win]
        d = (self.V[win] - oldV) * mw[..., None]
        if not d.any():
            return 0.0
        dr1 = self._b(d, 0) / self.Gm[0][win][..., None]
        o0 = float((mw[..., None] * self.r1[win] ** 2).sum() + self.lam * (mw * self.r6[win] ** 2).sum())
        self.r1[win] += dr1
        self.q1[win] += self._b(mw[..., None] * dr1 / self.Gm[0][win][..., None], 0)
        dr6 = self._b(np.ascontiguousarray(d[..., 0]), 1) / self.Gm[1][win]
        self.r6[win] += dr6
        self.q6[win] += self._b(mw * dr6 / self.Gm[1][win], 1)
        return float((mw[..., None] * self.r1[win] ** 2).sum() + self.lam * (mw * self.r6[win] ** 2).sum()) - o0


def trace(cx, cy, ux, uy, inside, half_px):
    """Path through (cx, cy) along the unsigned unit field (ux, uy), up to half_px each way, 1 px steps."""
    H, W = inside.shape
    out = []
    for sgn in (1.0, -1.0):
        x, y = cx, cy
        vx, vy = ux[int(y), int(x)] * sgn, uy[int(y), int(x)] * sgn
        pts = []
        for _ in range(int(half_px)):
            xi, yi = int(x), int(y)
            u0, u1 = ux[yi, xi], uy[yi, xi]
            if u0 * vx + u1 * vy < 0:
                u0, u1 = -u0, -u1
            vx, vy = u0, u1
            x, y = x + u0, y + u1
            if not (0 <= x < W and 0 <= y < H) or not inside[int(y), int(x)]:
                break
            pts.append((x, y))
        out.append(pts)
    path = out[1][::-1] + [(cx, cy)] + out[0]
    return np.array(path, np.float32), len(out[1])


def straight(cx, cy, a, inside, half_px):
    """Straight path through (cx, cy) at angle a, 1 px steps, cut where it leaves the subject."""
    H, W = inside.shape
    u = np.array([math.cos(a), math.sin(a)], np.float32)
    t = np.arange(-int(half_px), int(half_px) + 1, dtype=np.float32)
    pts = np.array([cx, cy], np.float32) + t[:, None] * u
    okp = (pts[:, 0] >= 0) & (pts[:, 0] < W) & (pts[:, 1] >= 0) & (pts[:, 1] < H)
    okp[okp] = inside[pts[okp, 1].astype(int), pts[okp, 0].astype(int)]
    s0 = int(half_px)
    bad = np.nonzero(~okp)[0]
    lo = bad[bad < s0].max() + 1 if (bad < s0).any() else 0
    hi = bad[bad > s0].min() if (bad > s0).any() else len(pts)
    return pts[lo:hi], s0 - lo


def best_intervals(g, s0, nmin):
    """Per row of g (K x n): max-sum interval [i, j] containing s0 with j - i + 1 >= nmin. Returns (v, i, j) arrays."""
    K, n = g.shape
    if n < nmin:
        return np.full(K, -np.inf), np.zeros(K, int), np.zeros(K, int)
    S = np.concatenate([np.zeros((K, 1)), np.cumsum(g, axis=1)], axis=1)
    j = s0 + np.argmax(S[:, s0 + 1:], axis=1)
    i = np.argmin(S[:, :s0 + 1], axis=1)
    v = S[np.arange(K), j + 1] - S[np.arange(K), i]
    short = j - i + 1 < nmin
    if short.any():  # fixed-length windows of nmin that contain s0
        lo, hi = max(0, s0 - nmin + 1), min(s0, n - nmin)
        if hi < lo:
            v[short] = -np.inf
        else:
            st = np.arange(lo, hi + 1)
            Wv = S[short][:, st + nmin] - S[short][:, st]
            b_ = np.argmax(Wv, axis=1)
            v[short], i[short], j[short] = Wv[np.arange(len(b_)), b_], st[b_], st[b_] + nmin - 1
    return v, i, j


DETAIL_ERR = float(os.environ.get("DETAIL_ERR", "3.0"))
REFILL = int(os.environ.get("REFILL", "1"))
PASSES = [  # (max length mm, min length mm, stitch lo, hi, seed spacing mm, field)
    dict(L=14.0, Lmin=4.0, lo=2.5, hi=4.5, sp=1.0, field="smooth", rounds=3),
    dict(L=9.0, Lmin=3.0, lo=2.0, hi=3.5, sp=0.8, field="fine", rounds=3),
    dict(L=5.0, Lmin=2.0, lo=1.2, hi=2.5, sp=0.7, field="fine", rounds=1, dirs=True, seed_err=DETAIL_ERR),
]


def place(cv, fields, rng, log, strokes, island=0.0, passes=None, thr_mm=300.0, cost_mm=40.0, family=None):
    family = family or FAMILY_DE
    first = [not any(st[0] == k for st in strokes) for k in range(cv.K)]
    H, W = cv.H, cv.W
    inside = cv.m > 0
    for pi, ps in enumerate(passes or PASSES):
        c2, s2 = fields[ps["field"]]
        th_ = 0.5 * np.arctan2(s2, c2)
        ux, uy = np.cos(th_).astype(np.float32), np.sin(th_).astype(np.float32)
        for rd in range(ps["rounds"]):
            sp = ps["sp"] * P
            gy, gx = np.mgrid[sp / 2:H:sp, sp / 2:W:sp]
            gx = (gx + rng.uniform(-sp / 2, sp / 2, gx.shape)).clip(0, W - 1).ravel()
            gy = (gy + rng.uniform(-sp / 2, sp / 2, gy.shape)).clip(0, H - 1).ravel()
            ok = inside[gy.astype(int), gx.astype(int)]
            gx, gy = gx[ok], gy[ok]
            err = np.linalg.norm(cv.r1[gy.astype(int), gx.astype(int)], axis=1) + np.abs(cv.r6[gy.astype(int), gx.astype(int)])
            keep = err > ps.get("seed_err", SEED_ERR)  # nothing to fix here
            gx, gy, err = gx[keep], gy[keep], err[keep]
            o = np.argsort(-err)
            acc, gl = 0, []
            for idx in o:
                x, y = gx[idx], gy[idx]
                if cv.tot[int(y), int(x)] >= cv.cap:
                    continue
                cands = [trace(x, y, ux, uy, inside, ps["L"] / 2 * P)]
                if ps.get("dirs"):  # detail: straight strokes at 8 angles too; the error picks the direction
                    cands += [straight(x, y, a, inside, ps["L"] / 2 * P) for a in np.arange(8) * np.pi / 8]
                ref = cv.p4 if ps.get("dirs") else cv.pb
                dpb = np.linalg.norm(cv.C[:cv.K] - ref[int(y), int(x)], axis=1)
                fam = np.nonzero(dpb <= dpb.min() + family)[0]
                allp = np.vstack([c[0] for c in cands])
                xa, ya = np.clip(allp[:, 0].astype(int), 0, W - 1), np.clip(allp[:, 1].astype(int), 0, H - 1)
                ga = cv.gains(xa, ya)[fam] - cost_mm / P
                ga[:, cv.tot[ya, xa] >= cv.cap] = -1e12
                ga[cv.edge[fam][:, ya, xa]] = -1e12
                best, off = None, 0
                for path, s0 in cands:
                    n_ = len(path)
                    xi, yi = xa[off:off + n_], ya[off:off + n_]
                    v, i, j = best_intervals(ga[:, off:off + n_], s0, int(ps["Lmin"] * P))
                    off += n_
                    for q in np.argsort(-v)[:2]:
                        if v[q] == -np.inf:
                            break
                        k = fam[q]
                        vv = v[q]
                        if first[k] is False and cv.near[yi[i[q]:j[q] + 1], xi[i[q]:j[q] + 1]].max() < k:
                            vv -= island
                        if best is None or vv > best[0]:
                            best = (vv, k, i[q], j[q], path)
                if best is None:
                    continue
                v, k, i, j, path = best
                if not v > thr_mm * (j - i + 1) / P:
                    continue
                sub = path[i:j + 1] / P
                ndl = G.run_stitches(sub, rng, ps["lo"], ps["hi"])
                if len(ndl) < 2:
                    continue
                cv.apply(ndl * P, k)
                strokes.append([k, ndl, pi])
                first[k] = False
                gl.append(v / ((j - i + 1) / P))
                acc += 1
            log(f"pass {pi} round {rd}: +{acc} strokes (total {len(strokes)}), internal dE {cv.de_mean():.2f}, gain/mm p10/50/90 {np.percentile(gl, [10, 50, 90]).round(0) if gl else []}")
            if acc < 0.02 * len(gx):
                break
    return strokes


def hidden_frac(hide, a, b):
    n = max(2, int(np.linalg.norm(b - a) * P) + 1)
    t = np.linspace(0, 1, n)[:, None]
    q = (a + (b - a) * t) * P
    xi = np.clip(q[:, 0].astype(int), 0, hide.shape[1] - 1)
    yi = np.clip(q[:, 1].astype(int), 0, hide.shape[0] - 1)
    return float(hide[yi, xi].mean())


def route_hidden(hide, soft, a, b, extra=0.0, vis=None):
    """Cheapest path a -> b (mm): truly hidden pixels cost 1, similar-shade pixels SOFT_COST, others 30; None if more
    than VIS_MM of it shows on a contrasting colour. Needle points <= TRAVEL_MAX apart, chords kept on cover."""
    d = np.linalg.norm(b - a)
    mg = max(2.0, 0.5 * d) + extra
    x0, y0 = int(max(0, min(a[0], b[0]) - mg) * P), int(max(0, min(a[1], b[1]) - mg) * P)
    x1, y1 = int(min(hide.shape[1], (max(a[0], b[0]) + mg) * P)), int(min(hide.shape[0], (max(a[1], b[1]) + mg) * P))
    hs, ss = hide[y0:y1, x0:x1] > 0, soft[y0:y1, x0:x1] > 0
    cost = np.where(hs, 1.0, np.where(ss, SOFT_COST, 30.0))
    ia = (min(int(a[1] * P) - y0, cost.shape[0] - 1), min(int(a[0] * P) - x0, cost.shape[1] - 1))
    ib = (min(int(b[1] * P) - y0, cost.shape[0] - 1), min(int(b[0] * P) - x0, cost.shape[1] - 1))
    path, c = route_through_array(cost, ia, ib, fully_connected=True, geometric=True)
    path = np.array(path)
    pc = cost[path[:, 0], path[:, 1]]
    if (pc >= 30).sum() > (vis or VIS_MM) * P or ((pc > 1) & (pc < 30)).sum() > SOFT_MAX_MM * P or \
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


def stroke_mask(p, shape):
    q = p * P
    x0, y0 = max(0, int(q[:, 0].min()) - 3), max(0, int(q[:, 1].min()) - 3)
    x1, y1 = min(shape[1], int(q[:, 0].max()) + 4), min(shape[0], int(q[:, 1].max()) + 4)
    m = np.zeros((max(1, y1 - y0), max(1, x1 - x0)), np.uint8)
    cv2.polylines(m, [np.round((q - [x0, y0]) * 16).astype(np.int32).reshape(-1, 1, 2)], False, 1, TH, cv2.LINE_8, shift=4)
    return (slice(y0, y1), slice(x0, x1)), m[:y1 - y0, :x1 - x0] > 0


def offflow(field, a, b):
    """sin^2 of the angle between connector a -> b and the stroke field at its midpoint."""
    c2, s2 = field
    m = ((a + b) / 2 * P).astype(int)
    y, x = min(c2.shape[0] - 1, max(0, m[1])), min(c2.shape[1] - 1, max(0, m[0]))
    t = 0.5 * math.atan2(s2[y, x], c2[y, x])
    return math.sin(math.atan2(b[1] - a[1], b[0] - a[0]) - t) ** 2


def chain(strokes, comp, soft, later, pos, stats, field, knn=16):
    """Greedy chain of one colour's strokes, one hide component at a time. A connector is hidden where a later
    colour shows or where a stroke of this colour not yet sewn will cover it (travel first, the stroke over it);
    similar visible shades (soft) are a costlier fallback (visible connector); else trim."""
    n = len(strokes)
    comp = np.asarray(comp)
    E = np.array([p[0] for p in strokes] + [p[-1] for p in strokes])
    tree = cKDTree(E)
    used = np.zeros(n, bool)
    pend = np.zeros(later.shape, np.uint8)
    sm = [stroke_mask(p, later.shape) for p in strokes]
    for w_, m_ in sm:
        pend[w_][m_] += 1
    hide = later | (pend > 0)
    seq, conns = [], []
    cur, cc = pos, None
    while not used.all():
        best = None
        if cur is not None:
            kq = min(len(E), knn)
            while True:
                dd, ii = tree.query(cur, k=kq)
                dd, ii = np.atleast_1d(dd), np.atleast_1d(ii)
                ok = ~used[ii % n]
                same = ok & (comp[ii % n] == cc)
                if same.any() or kq >= len(E) or (not (~used & (comp == cc)).any() and ok.any()):
                    break
                kq = min(len(E), kq * 4)
            pick = same if same.any() else ok
            cand = [(d_, i_) for d_, i_ in zip(dd[pick], ii[pick])]
            # field-weighted: a connector across the strands reads as a stray stitch
            cand.sort(key=lambda c: c[0] * (1 + 4 * offflow(field, cur, strokes[c[1] % n][0 if c[1] < n else -1])))
            for hm in (hide, soft):
                for d_, i_ in cand:
                    p = strokes[i_ % n] if i_ < n else strokes[i_ % n][::-1]
                    if d_ <= 1.0 or (1 - hidden_frac(hm, cur, p[0])) * d_ <= 0.3:
                        best = (i_ % n, p, "travel" if d_ > 1.0 else "plain", None)
                        break
                if best is not None:
                    break
            if best is None and same.any():  # route to the 4 nearest; keep the least visible
                opts = []
                for d_, i_ in sorted(cand)[:4]:
                    p = strokes[i_ % n] if i_ < n else strokes[i_ % n][::-1]
                    for ex in (0.0, 15.0):
                        t = route_hidden(hide, soft, cur, p[0], extra=ex)
                        if t is not None:
                            Q = np.vstack([cur, t])
                            vis = sum((1 - hidden_frac(hide, a, b)) * np.linalg.norm(b - a) for a, b in zip(Q[:-1], Q[1:]))
                            opts.append((vis + 0.1 * d_, i_ % n, p, t))
                            break
                    if opts and opts[-1][0] < 0.5:
                        break
                for d_, i_ in (sorted(cand)[:8] if not opts else []):  # last resort before a trim: up to 3 mm on show
                    p = strokes[i_ % n] if i_ < n else strokes[i_ % n][::-1]
                    t = route_hidden(hide, soft, cur, p[0], extra=20.0, vis=3.0)
                    if t is not None:
                        opts.append((0, i_ % n, p, t))
                        break
                if opts:
                    _, i_, p, t = min(opts, key=lambda o: o[0])
                    best = (i_, p, "travel", t)
            if best is None:
                d_, i_ = sorted(cand)[0]
                best = (i_ % n, strokes[i_ % n] if i_ < n else strokes[i_ % n][::-1], "trim", None)
        else:
            best = (0, strokes[0], None, None)
        i, p, kind, t = best
        used[i] = True
        cc = comp[i]
        if kind == "travel" and t is None:
            t = G.clean(G.subdivide(np.vstack([cur, p[0]]), G.TRAVEL_MAX), 1.0)[1:]
            stats["straight"] += 1
        elif kind == "travel":
            stats["routed"] += 1
        if kind == "travel":
            Q = np.vstack([cur, t])
            Lt = float(G.arclen(Q)[-1])
            stats["travel_mm"] += Lt
            hid = sum(hidden_frac(hide, a, b) * np.linalg.norm(b - a) for a, b in zip(Q[:-1], Q[1:]))
            if hid < 0.9 * Lt:  # shows on a similar shade: a visible connector
                kind = "soft_travel"
                stats["visible_conn_mm"] = stats.get("visible_conn_mm", 0.0) + Lt - hid
                stats.setdefault("vis_hist", []).append(Lt - hid)
        if kind == "trim" and not seq:
            kind = None  # the colour change already cut the thread: plain jump to the first stroke
        stats["trim"] += kind == "trim"
        seq.append(dict(pts=p, tags=["fur"] * len(p), rev=False))
        conns.append(None if kind is None else (kind, t))
        cur = p[-1]
        w_, m_ = sm[i]
        pend[w_][m_] -= 1
        hide[w_] = later[w_] | (pend[w_] > 0)
    return seq, conns


def add_lines(cv, ridges, s, strokes, rng, log):
    """Thin ridge lines (whiskers, lashes, strands; base find_lines) as candidate strokes in their own geometry:
    the thread is the one whose best interval (>= 3 mm, inside the subject) reduces the error most; the stack cap
    is relaxed by one (lines lie on top). Returns the number added."""
    inside = cv.m > 0
    n0 = len(strokes)
    for q, pol, con in sorted(ridges, key=lambda r: -len(r[0])):
        p = G.subdivide(q.astype(float) * s * P, 1.0)
        okp = inside[np.clip(p[:, 1].astype(int), 0, cv.H - 1), np.clip(p[:, 0].astype(int), 0, cv.W - 1)]
        okp &= (p[:, 0] >= 0) & (p[:, 0] < cv.W) & (p[:, 1] >= 0) & (p[:, 1] < cv.H)
        # split at mask exits; keep each run of samples inside
        idx = np.nonzero(np.diff(np.concatenate([[0], okp.astype(int), [0]])))[0].reshape(-1, 2)
        for a, b in idx:
            if b - a < 3 * P:
                continue
            path = p[a:b]
            xi, yi = path[:, 0].astype(int), path[:, 1].astype(int)
            g = cv.gains(xi, yi) - 40.0 / P
            g[:, cv.tot[yi, xi] > cv.cap] = -1e12
            v, i, j = best_intervals(g, len(path) // 2, int(3 * P))
            # polarity: a bright line takes a thread lighter than the photo around it, a dark one darker
            Lr = cv.pb[yi, xi, 0].mean()
            v[(cv.C[:cv.K, 0] < Lr + 8) if pol == "bright" else (cv.C[:cv.K, 0] > Lr - 8)] = -np.inf
            k = int(np.argmax(v))
            if not v[k] > -LINE_TOL * (j[k] - i[k] + 1) / P:  # the 1 mm blur barely sees a 0.2 mm whisker
                continue
            ndl = G.run_stitches(path[i[k]:j[k] + 1] / P, rng, 1.5, 3.0)
            if len(ndl) >= 2:
                cv.apply(ndl * P, k)
                strokes.append([k, ndl, 9])
    log(f"lines: +{len(strokes) - n0} of {len(ridges)} ridges, internal dE {cv.de_mean():.2f}")


def grow_palette(cv, photo, log, err_de=8.0, min_mm2=2.0, far_de=12.0, max_new=3, max_total=12):
    """Connected regions where the blurred render still misses the photo by > err_de after a pilot placement: their
    median photo colour becomes a new thread when it is > far_de from every thread (eyes, lips, saturated hues)."""
    mk = cv.m > 0
    bad = (np.linalg.norm(cv.r1, axis=2) > err_de) & mk
    n, cl, st, _ = cv2.connectedComponentsWithStats(bad.astype(np.uint8), connectivity=8)
    p4 = cv.p4
    cands = []
    for i in range(1, n):
        a = st[i, cv2.CC_STAT_AREA] / P / P
        if a < min_mm2:
            continue
        px = p4[cl == i]
        c = np.median(px, axis=0)
        d = np.linalg.norm(cv.C - c, axis=1).min()  # fabric included: bare fabric already gives this colour
        if d > far_de:
            cands.append([a * d, c, a])
    out = []
    for sc_, c, a in sorted(cands, key=lambda t: -t[0]):
        if len(out) >= max_new or cv.K + len(out) >= max_total:
            break
        if all(np.linalg.norm(c - o) > far_de for o in out):
            out.append(c)
    log(f"palette growth: {len(cands)} far regions, +{len(out)} threads", [np.round(o, 0).tolist() for o in out])
    return [list(map(float, o)) for o in out]


def prune(cv, strokes, T, log):
    """Remove whole colour islands (components of dilated top >= k holding colour-k strokes) whose removal costs
    less error than a trim (T). Lightest colour first: its islands cost trims nothing later can hide."""
    r = int(round(NEAR_MM * P))
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    removed = 0
    for k in range(cv.K - 1, -1, -1):
        idx = [i for i, st in enumerate(strokes) if st[0] == k]
        if not idx:
            continue
        n, cl = cv2.connectedComponents(cv2.dilate(cv.hide(k).astype(np.uint8), ker), connectivity=8)
        comp = {}
        for i in idx:
            x, y = (strokes[i][1][len(strokes[i][1]) // 2] * P).astype(int)
            comp.setdefault(int(cl[min(cv.H - 1, y), min(cv.W - 1, x)]), []).append(i)
        if len(comp) <= 1:
            continue
        # keep the island with most strokes; try removing the others, smallest first
        for lb, ii in sorted(comp.items(), key=lambda kv: len(kv[1]))[:-1]:
            dob = sum(cv.apply(strokes[i][1] * P, k, -1) for i in ii)
            if dob > T:
                for i in ii:
                    cv.apply(strokes[i][1] * P, k, 1)
            else:
                for i in ii:
                    strokes[i][0] = -1
                removed += len(ii)
    strokes[:] = [st for st in strokes if st[0] >= 0]
    log(f"prune: removed {removed} strokes, internal dE {cv.de_mean():.2f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--width-mm", type=float, default=120)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--fabric-rgb", default="236,232,224", help="fabric colour the optimiser can leave showing")
    args = ap.parse_args()
    FABRIC[0] = tuple(int(v) for v in args.fabric_rgb.split(","))
    t0 = time.time()
    log = lambda *a: print(f"[{time.time() - t0:6.1f}s]", *a, flush=True)
    img = cv2.imread(args.image)
    h, w = img.shape[:2]
    s = args.width_mm / w
    Wm, Hm = args.width_mm, h * s
    mask, minfo = A.subject_mask(img, args.width_mm)
    if minfo["synthetic"]:
        log("flat art: base/generate.py")
        sys.argv = [os.path.join(BASE, "generate.py"), args.image, "--width-mm", str(args.width_mm), "--out", args.out,
                    "--seed", str(args.seed)]
        return G.main()
    rng = np.random.default_rng(args.seed)
    G.BOUNDS[:] = [Wm, Hm]
    shape = (int(round(Hm * P)), int(round(Wm * P)))
    photo = A.lab_of(cv2.resize(img, (shape[1], shape[0]), interpolation=cv2.INTER_AREA))
    mc = cv2.resize(mask.astype(np.uint8), (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST) > 0
    lab = A.lab_of(img)
    cols, ktable, K, extra = A.palette(lab, mask, seed=args.seed, s=s, de_target=PAL_DE, outlier_de=PAL_OUT, kmax=12)
    threads = [sc.Thread(A.lab2rgb(c), f"c{i + 1}") for i, c in enumerate(cols)]
    pal = np.array([lab_rgb(t.rgb) for t in threads], np.float32)
    log(f"palette K={K} +{extra}: {len(cols)} threads", [t.rgb for t in threads])
    theta, coh = A.direction_field(img, s, sigma=max(6.0, 1.2 / s), blur=max(5.0, 1.0 / s))
    c2i, s2i = np.cos(2 * theta).astype(np.float32), np.sin(2 * theta).astype(np.float32)
    rs = lambda a: cv2.resize(a, (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)
    fine = (rs(c2i), rs(s2i))
    smooth = (cv2.GaussianBlur(fine[0], (0, 0), 3.0 * P), cv2.GaussianBlur(fine[1], (0, 0), 3.0 * P))
    fields = dict(fine=fine, smooth=smooth)
    if GROW:  # error-driven palette: a pilot placement shows which photo colours no thread mix reaches
        cv = Canvas(photo, mc, pal, cap=2)
        place(cv, fields, rng, log, [], passes=PASSES[:1])
        new = grow_palette(cv, photo, log)
        if new:
            cols = sorted([list(map(float, c)) for c in cols] + new, key=lambda c: c[0])
            threads = [sc.Thread(A.lab2rgb(c), f"c{i + 1}") for i, c in enumerate(cols)]
            pal = np.array([lab_rgb(t.rgb) for t in threads], np.float32)
            log(f"palette grown to {len(cols)}", [t.rgb for t in threads])
    cv = Canvas(photo, mc, pal, cap=2)
    log(f"canvas {shape}, start internal dE {cv.de_mean():.2f}")
    strokes = []
    place(cv, fields, rng, log, strokes, island=ISLAND * 0.1, passes=PASSES[:2])
    if LINES:
        add_lines(cv, A.find_lines(img, mask, s, theta, coh), s, strokes, rng, log)
    place(cv, fields, rng, log, strokes, island=ISLAND * 0.1, passes=PASSES[2:])
    for it in range(REFILL):
        prune(cv, strokes, ISLAND, log)
        # refill: holes left by pruned islands take the nearest CONNECTED colour, so the family is wider
        place(cv, fields, rng, log, strokes, island=ISLAND, passes=PASSES[1:], family=2.5 * FAMILY_DE)
    prune(cv, strokes, ISLAND, log)
    # a colour carrying < MIN_COLOUR_MM of thread is not worth a colour change: drop it
    for k in range(cv.K):
        mm = sum(G.arclen(p)[-1] for kk, p, _ in strokes if kk == k)
        if 0 < mm < MIN_COLOUR_MM:
            for st in strokes:
                if st[0] == k:
                    cv.apply(st[1] * P, k, -1)
                    st[0] = -1
            strokes[:] = [st for st in strokes if st[0] >= 0]
            log(f"colour {k} dropped ({mm:.0f} mm)")

    # --- routing: per colour, dark -> light --------------------------------------------------------------
    blocks, comp_log, rstats = [], [], dict(strokes=len(strokes), straight=0, routed=0, trim=0, travel_mm=0.0)
    pos = None
    for k in range(len(cols)):
        ps = [p for kk, p, _ in strokes if kk == k]
        if not ps:
            continue
        cm = cv2.dilate((cv.cnt[k] > 0).astype(np.uint8), np.ones((5, 5), np.uint8))
        n, cl, st, _ = cv2.connectedComponentsWithStats(cm, connectivity=8)
        ext, cs = [], []
        for p in ps:
            x, y = (p[len(p) // 2] * P).astype(int)
            lb = cl[min(shape[0] - 1, y), min(shape[1] - 1, x)]
            c = G.comp_mm(st[lb, cv2.CC_STAT_AREA] / P / P if lb > 0 else 0.0)
            ext.append(G.inside_design(G.extend(p, c)))
            cs.append(c)
        comp_log.append(dict(element=f"c{k + 1}", strokes=len(ps), comp_mm_mean=round(float(np.mean(cs)), 3),
                             comp_mm_max=round(float(np.max(cs)), 3)))
        hide = cv.hide(k).astype(np.uint8)
        r_ = int(round(NEAR_MM * P))
        ncomp, comp = cv2.connectedComponents(cv2.dilate(hide, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r_ + 1, 2 * r_ + 1))))
        lab_ = [int(comp[min(cv.H - 1, int(p[len(p) // 2][1] * P)), min(cv.W - 1, int(p[len(p) // 2][0] * P))]) for p in ext]
        t0_ = rstats["trim"]
        seq, conns = chain(ext, lab_, hide, cv.top > k, pos, rstats, fine)
        log(f"colour {k}: {len(ext)} strokes in {len(set(lab_))} hide components, {rstats['trim'] - t0_} trims")
        blocks.append(dict(color=k, seq=seq, conns=conns))
        pos = seq[-1]["pts"][-1]
    vh = np.array(rstats.pop("vis_hist", [0.0]))
    rstats["vis_conn_n"] = len(vh)
    rstats["vis_conn_over_2mm_mm"] = float(vh[vh > 2].sum())
    rstats["vis_conn_le_1mm_mm"] = float(vh[vh <= 1].sum())
    log("routing:", {k: round(v, 1) for k, v in rstats.items()})
    if os.environ.get("DBG_STROKES"):  # strokes only (no connectors, no pull comp): sim-vs-eval gap check
        d0 = sc.Design(Wm, Hm, threads)
        for k in range(len(cols)):
            for kk, p, _ in strokes:
                if kk == k:
                    d0.color(k)
                    d0.jump(*p[0], trim=True)
                    for q in p:
                        d0.stitch(*q)
        sc.write_emb_svg(d0, args.out + "_strokes.emb.svg")
    design = G.emit(blocks, Wm, Hm, threads)
    log("emitted")
    if os.environ.get("DBG_RENDER"):  # connectors red, travel magenta
        dd = sc.Design(Wm, Hm, threads + [sc.Thread((255, 0, 0))],
                       [sc.Cmd(c.x, c.y, c.op, len(threads) if c.tag in ("connector", "hop") else c.color, c.tag) for c in design.cmds])
        sc.render(dd, args.out + "_conn.png", debug=True)
    m = sc.metrics(design)
    log("metrics")
    out = args.out
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    sc.render(design, out + "_render.png")
    sc.write_emb_svg(design, out + ".emb.svg", name=os.path.basename(out))
    m.update(palette=[t.rgb for t in threads], strokes=len(strokes), internal_de=round(cv.de_mean(), 2),
             routing={k: round(v, 1) for k, v in rstats.items()}, pull_compensation=comp_log, runtime_s=round(time.time() - t0, 1))
    json.dump(m, open(out + "_metrics.json", "w"), indent=1, default=str)
    print(json.dumps({k: v for k, v in m.items() if k != "pull_compensation"}, default=str))


if __name__ == "__main__":
    main()
