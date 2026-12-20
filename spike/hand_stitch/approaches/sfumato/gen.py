#!/usr/bin/env python3
"""Sfumato (Embird-style) photo -> running-stitch meanders. Same CLI as base/generate.py.

python gen.py samples/man.jpg --width-mm 120 --out approaches/sfumato/out/man

Photos: every pixel blends the two palette threads that bracket its colour (pair chosen on 1 mm-aggregated
residuals). The thread sewn first is a full layer there, the later one covers its share on top. Contour-parallel
lines 0.4 mm apart (one thread layer) are switched per thread by a golden-ratio ordered dither on the line index, so
local line density = coverage. Most scattered thread sewn first; each thread is one block of meander fragments whose
connectors are routed under later threads or along in-tone cells (route_owned), else trimmed. See NOTES.md.
Flat art (analysis says synthetic): the base pipeline unchanged.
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
from skimage import measure

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "base")
sys.path.insert(0, BASE)
import analysis as A  # noqa: E402
import generate as G  # noqa: E402
import stitchcore as sc  # noqa: E402

GPPM = 5.0  # analysis grid px/mm (0.2 mm)
ROW = 0.4  # line spacing = thread width: exactly one layer
GOLD = 0.6180339887
MIN_RUN = float(os.environ.get("SF_MIN_RUN", 1.6))  # mm: shorter colour runs along a line join their neighbour (each run is a piece to route)
COV_BLUR = float(os.environ.get("SF_COV_BLUR", 0.3))  # mm
SNAP = 0.12  # blend weights below SNAP / above 1-SNAP snap to one shade (sparse lines are in-band stripe noise)


PAIR_SIGMA = 1.0  # mm: the bracketing pair is chosen on residuals aggregated over this scale (coherent layers)


def pair_blend(P, C):
    """Per pixel the two palette colours i < j (dark -> light) whose segment passes nearest to P, with weight t of
    the lighter one. The pair is chosen on Gaussian-aggregated residuals (stereo-style cost aggregation): per-pixel
    argmin flipped between near-equal pairs and shredded every layer into islands."""
    pairs = [(i, j) for i in range(len(C)) for j in range(i + 1, len(C))]
    R = np.empty((len(pairs),) + P.shape[:2], np.float32)
    Ts = np.empty_like(R)
    for n, (i, j) in enumerate(pairs):
        v = C[j] - C[i]
        t = np.clip(((P - C[i]) @ v) / float(v @ v), 0, 1)
        Ts[n] = t
        R[n] = cv2.GaussianBlur(np.linalg.norm(P - (C[i] + t[..., None] * v), axis=-1) ** 2, (0, 0), PAIR_SIGMA * GPPM)
    b = np.argmin(R, 0)
    pi = np.array(pairs)
    I, J = pi[b, 0], pi[b, 1]
    T = np.take_along_axis(Ts, b[None], 0)[0]
    T = np.where(T < SNAP, 0, np.where(T > 1 - SNAP, 1, T))
    return I, J, T


def contour_lines(mask_g, comp_g):
    """Contour-parallel lines of the subject (levels of the signed distance in mm, ROW apart; the outermost sits
    comp mm outside the edge = pull compensation). Returns [(k, polyline mm)]."""
    din = ndi.distance_transform_edt(mask_g) / GPPM
    dout = ndi.distance_transform_edt(~mask_g) / GPPM
    phi = cv2.GaussianBlur((din - dout + comp_g).astype(np.float32), (0, 0), 0.25 * GPPM)
    out = []
    k = 0
    while True:
        lev = ROW / 2 + k * ROW
        if lev > phi.max():
            break
        for c in measure.find_contours(phi, lev):
            p = c[:, ::-1] / GPPM  # (x, y) mm
            if G.arclen(p)[-1] >= 1.0:
                out.append((k, p))
        k += 1
    return out


VIS_MAX = float(os.environ.get("SF_VIS_MAX", 4.5))  # contrast-weighted visible mm a connector may show, else trim
DETOUR = (2.0, 6.0)  # a routed connector may be at most 2 d + 6 mm long


def route_owned(blocks, owner, rank, inside, cov, lab_s, C):
    """Connectors on the topmost-thread raster (GPPM): a connector of thread c is hidden where a LATER thread is on
    top (cost 1), nearly invisible on its own lines (+2.4), elsewhere visible with cost 1 + 24 (dE(thread, photo)/25)^2;
    off the subject 1000. Shortcut: skimage
    route_through_array (Dart: own Dijkstra on a small window)."""
    from skimage.graph import route_through_array
    stats = dict(direct=0, travel=0, connector=0, trim=0, vis_mm=0.0, conn_mm=0.0)
    gh, gw = owner.shape
    # exact later-stitch cover (stitchcore's raster) for honest 'travel' tags
    after = [None] * len(blocks)
    cover = np.zeros((int(G.BOUNDS[1] * G.PPM) + 1, int(G.BOUNDS[0] * G.PPM) + 1), np.uint8)
    for bi in range(len(blocks) - 1, -1, -1):
        after[bi] = cover.copy()
        for ch in blocks[bi]["seq"]:
            G.draw(cover, ch["pts"])
    for bi, blk in enumerate(blocks):
        r = rank[blk["color"]]
        rk = np.where(owner >= 0, np.asarray(rank)[np.maximum(owner, 0)], -1)
        # visible thread is cheap where this colour is part of the local blend anyway (in-tone meander line)
        # visible thread costs by its contrast to the photo there (in-tone runs read as one more meander line)
        off = np.clip(np.linalg.norm(lab_s - C[blk["color"]], axis=-1) / 25.0, 0, 1) ** 2
        vis_w = np.where(rk > r, 0.0, np.where(rk == r, 0.1, off))
        cost = np.where(~inside, 1000.0, 1.0 + 24.0 * vis_w)
        conns = [None]
        seq = blk["seq"]
        for i in range(1, len(seq)):
            a, b = seq[i - 1]["pts"][-1], seq[i]["pts"][0]
            d = float(np.linalg.norm(b - a))
            ia = np.clip((a * GPPM).astype(int), 0, [gw - 1, gh - 1])
            ib = np.clip((b * GPPM).astype(int), 0, [gw - 1, gh - 1])
            if d <= 0.8:  # meander turn; skipping the piece start instead (all stitches >= 1 mm) cost detail_corr 0.03
                conns.append(("plain", None))
                stats["direct"] += 1
                continue
            n = max(1, int(math.ceil(d / 2.0)))
            line = a + (b - a) * (np.arange(1, n + 1) / n)[:, None]
            sl = np.linspace(0, 1, max(2, int(d * GPPM) + 1))
            cs = cost[np.clip(((a[1] + (b[1] - a[1]) * sl) * GPPM).astype(int), 0, gh - 1),
                      np.clip(((a[0] + (b[0] - a[0]) * sl) * GPPM).astype(int), 0, gw - 1)]
            if d * float(np.mean((cs - 1.0) / 24.0)) <= 0.5:  # straight is (nearly) hidden: no detour
                hid = G.uncovered(after[bi], np.vstack([a, line])) <= 0.05 * d
                conns.append(("travel" if hid else "soft_travel", line))
                stats["travel" if hid else "connector"] += 1
                stats["conn_mm"] += d
                continue
            mg = int((2.0 + 0.3 * d) * GPPM)
            x0, y0 = max(0, min(ia[0], ib[0]) - mg), max(0, min(ia[1], ib[1]) - mg)
            x1, y1 = min(gw, max(ia[0], ib[0]) + mg + 1), min(gh, max(ia[1], ib[1]) + mg + 1)
            sub = cost[y0:y1, x0:x1]
            path, _ = route_through_array(sub, (ia[1] - y0, ia[0] - x0), (ib[1] - y0, ib[0] - x0),
                                          fully_connected=True, geometric=True)
            path = np.array(path)
            cc = sub[path[:, 0], path[:, 1]]
            P = (path[:, ::-1] + [x0, y0] + 0.5) / GPPM
            P[0], P[-1] = a, b
            L = G.arclen(P)[-1]
            vis = L * float(np.mean((cc - 1.0) / 24.0))
            if vis > VIS_MAX or L > DETOUR[0] * d + DETOUR[1] or (cc >= 1000).any():
                conns.append(("trim", None))
                stats["trim"] += 1
                if os.environ.get("DBG"):
                    print("TRIM", blk["color"], round(d, 1), round(L, 1), round(vis, 1), bool((cc >= 1000).any()))
                continue
            P = measure.approximate_polygon(P, 0.25)  # pixel staircase -> straight runs (RDP)
            t = G.clean(G.subdivide(P, 2.5), 1.0)[1:]
            hidden = G.uncovered(after[bi], np.vstack([a, t])) <= 0.05 * L
            conns.append(("travel" if hidden else "soft_travel", t))
            stats["travel" if hidden else "connector"] += 1
            stats["vis_mm"] += vis
            stats["conn_mm"] += L
        blk["conns"] = conns
    return stats


def coverage(I, J, T, rank):
    """Layered sfumato coverage per thread for a sewing order `rank`: where a pixel blends darker thread I with lighter J
    at weight T, the one sewn first is a full layer and the later one has coverage = its share, on top.
    Visible shares are then exactly 1-T and T, and at most two layers stack."""
    rank = np.asarray(rank)
    first_i = rank[I] < rank[J]  # I sewn before J: I is the full layer, J its share on top (else the reverse)
    a = np.zeros((len(rank),) + I.shape, np.float32)
    for c in range(len(rank)):
        full = ((I == c) & first_i & (T < 1)) | ((J == c) & ~first_i & (T > 0))
        part = np.where((J == c) & first_i, T, 0) + np.where((I == c) & ~first_i, 1 - T, 0)
        a[c] = np.maximum(full, part)
    return a


def runs_on_line(k, p, a_c, th):
    """Pieces of line p where the coverage a_c exceeds the line's dither threshold th (gaps < MIN_RUN bridged, runs
    < MIN_RUN dropped); closed lines keep a run that wraps around."""
    cum = G.arclen(p)
    n = max(2, int(cum[-1] / 0.2) + 1)
    q = G.at(p, cum, np.linspace(0, cum[-1], n))
    on = ndi.map_coordinates(a_c, [q[:, 1] * GPPM - 0.5, q[:, 0] * GPPM - 0.5], order=1, mode="nearest") > th
    step = cum[-1] / (n - 1)
    gap = int(round(MIN_RUN / step))
    closed = np.linalg.norm(p[0] - p[-1]) < 0.3
    if on.all():
        return [q]
    if not on.any():
        return []
    if closed:  # rotate so the line starts in a gap
        r = int(np.argmin(on))
        q, on = np.roll(q[:-1], -r, 0), np.roll(on[:-1], -r)
    on = ndi.binary_closing(on, np.ones(gap)) | on if gap > 1 else on
    lab_, nr = ndi.label(on)
    out = []
    for i in range(1, nr + 1):
        idx = np.nonzero(lab_ == i)[0]
        seg = q[idx[0]:idx[-1] + 2] if idx[-1] + 1 < len(q) else q[idx[0]:idx[-1] + 1]
        if len(seg) >= 2 and G.arclen(seg)[-1] >= MIN_RUN:
            out.append(seg)
    return out


SPECK_MM = float(os.environ.get("SF_SPECK_MM", 25.0))  # thread length of a droppable speck cluster (last threads)
LATE = 3  # how many last-sewn threads may drop specks
LINK = 3.0  # mm: fragments this close belong to one cluster (sewn in one go, connectors along own lines)


def clusters(frs):
    """(count, label per fragment): fragments linked by gaps <= LINK. Shortcut: scipy cKDTree + connected_components
    (Dart: grid hashing + union-find)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    if not frs:
        return 0, np.zeros(0, int)
    P = np.vstack(frs)
    lab = np.concatenate([[i] * len(f) for i, f in enumerate(frs)])
    pr = cKDTree(P).query_pairs(LINK, output_type="ndarray")
    g = coo_matrix((np.ones(len(pr)), (lab[pr[:, 0]], lab[pr[:, 1]])), shape=(len(frs),) * 2)
    return connected_components(g, directed=False)


def n_clusters(frs):
    return clusters(frs)[0]


def drop_specks(frs, cov_c, late):
    """Small partial-coverage clusters of the last-sewn threads go: each costs a trim or a visible connector for a
    few mm of tint, and the full layer under it already covers the fabric."""
    if not late:
        return frs
    n, lab = clusters(frs)
    keep = np.ones(len(frs), bool)
    for c in range(n):
        idx = np.nonzero(lab == c)[0]
        L = sum(G.arclen(frs[i])[-1] for i in idx)
        P = np.vstack([frs[i] for i in idx])
        cv = ndi.map_coordinates(cov_c, [P[:, 1] * GPPM - 0.5, P[:, 0] * GPPM - 0.5], order=1, mode="nearest").mean()
        if L < SPECK_MM and cv < 0.7:
            keep[idx] = False
    return [f for f, k in zip(frs, keep) if k]


def order_clusters(items, pos):
    """Greedy nearest-end order, but cluster by cluster: plain greedy left stragglers behind and came back for them
    with long visible jumps."""
    ncl, cid = clusters([it["pts"] for it in items])
    left = {c: [i for i in range(len(items)) if cid[i] == c] for c in range(ncl)}
    seq = []
    while left:
        if pos is None:
            c = next(iter(left))
        else:  # next cluster: the one with the nearest fragment end
            c = min(left, key=lambda c: min(min(np.linalg.norm(items[i]["pts"][0] - pos), np.linalg.norm(items[i]["pts"][-1] - pos)) for i in left[c]))
        todo = left.pop(c)
        S0 = np.array([items[i]["pts"][0] for i in todo])
        S1 = np.array([items[i]["pts"][-1] for i in todo])
        alive = np.ones(len(todo), bool)
        for _ in range(len(todo)):
            if pos is None:
                j, rev = 0, False
            else:
                d0 = np.where(alive, np.linalg.norm(S0 - pos, axis=1), np.inf)
                d1 = np.where(alive, np.linalg.norm(S1 - pos, axis=1), np.inf)
                j0, j1 = int(np.argmin(d0)), int(np.argmin(d1))
                j, rev = (j1, True) if d1[j1] < d0[j0] else (j0, False)
            alive[j] = False
            it = items[todo[j]]
            pts = it["pts"][::-1] if rev else it["pts"]
            seq.append(dict(pts=pts, tags=it["tags"], rev=True))
            pos = pts[-1]
    return seq


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--width-mm", type=float, default=120)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    t0 = time.time()
    log = lambda *a: print(f"[{time.time() - t0:6.1f}s]", *a, flush=True)
    img = cv2.imread(args.image)
    mask, minfo = A.subject_mask(img, args.width_mm)
    if minfo["synthetic"]:  # flat art: the base flat-region path (tatami/satin/bean) as is
        log("flat art -> base pipeline")
        sys.argv = [sys.argv[0], args.image, "--width-mm", str(args.width_mm), "--out", args.out, "--seed", str(args.seed)]
        return G.main()
    rng = np.random.default_rng(args.seed)
    h, w = img.shape[:2]
    s = args.width_mm / w
    W, H = args.width_mm, h * s
    G.BOUNDS[:] = [W, H]
    G.TAG_MIN["fill"] = 1.0  # meander points closer than 1 mm to the previous needle point are skipped (prefer >= 1 mm)
    lab = A.lab_of(img)
    cols, ktable, K, extra = A.palette(lab, mask, seed=args.seed, s=s)
    cols = sorted(cols, key=lambda c: c[0])  # dark -> light (pair i < j convention; sewing order is chosen later)
    C = np.array(cols, np.float32)
    log(f"palette K={K} +{extra}: {len(C)} threads")

    gw, gh = int(round(W * GPPM)), int(round(H * GPPM))
    mask_g = cv2.resize(mask.astype(np.uint8), (gw, gh), interpolation=cv2.INTER_NEAREST) > 0
    lab_g = A.lab_of(cv2.resize(img, (gw, gh), interpolation=cv2.INTER_AREA))
    # pull compensation per subject component, from its area
    n, cl, st, _ = cv2.connectedComponentsWithStats(mask_g.astype(np.uint8), connectivity=8)
    comps = [G.comp_mm(st[i, cv2.CC_STAT_AREA] / GPPM ** 2) for i in range(n)]
    _, (ny, nx) = ndi.distance_transform_edt(~mask_g, return_indices=True)  # nearest subject pixel
    comp_g = np.array(comps, np.float32)[cl[ny, nx]]
    # outside the subject every pixel takes its nearest subject pixel's colour: the compensated outer line and the
    # pair/coverage blurs must not pick up background colours at the rim
    I, J, T = pair_blend(lab_g[ny, nx], C)
    comp_log = [dict(element=f"subject#{i}", type="contour_meander", area_mm2=round(st[i, cv2.CC_STAT_AREA] / GPPM ** 2, 1),
                     comp_mm=round(comps[i], 3)) for i in range(1, n)]
    comp_dist = ndi.distance_transform_edt(~mask_g) / GPPM
    domain = mask_g | (comp_dist <= comp_g)  # pull compensation: the outermost line sits comp mm further out
    levels = contour_lines(mask_g, comp_g)
    phase = rng.random(len(C))

    def build(rank):
        cov = coverage(I, J, T, rank)
        cov = np.stack([cv2.GaussianBlur(c, (0, 0), COV_BLUR * GPPM) for c in cov])
        frags = {}
        for k, p in levels:
            for c in range(len(C)):
                for q in runs_on_line(k, p, cov[c], min(0.97, (k * GOLD + phase[c]) % 1.0)):
                    frags.setdefault(c, []).append(q)
        return cov, frags

    # sewing order: the most scattered threads (most clusters of fragments) first, so their connectors travel under
    # later threads; the most connected thread last (nothing hides its connectors). Each pixel's pair puts its earlier
    # thread as the full layer and the later one as the partial layer on top.
    _, frags = build(list(range(len(C))))  # provisional dark -> light build, only to count clusters
    ncl = {c: n_clusters(frags.get(c, [])) for c in range(len(C))}
    order = sorted(range(len(C)), key=lambda c: (-ncl[c], cols[c][0]))
    rank = [order.index(c) for c in range(len(C))]
    log("clusters per thread (dark-first build):", ncl, "sewing order:", order)
    cov, frags = build(rank)
    before = sum(map(len, frags.values()))
    for c in frags:
        frags[c] = drop_specks(frags[c], cov[c], rank[c] >= len(C) - LATE)
    log(f"specks dropped: {before - sum(map(len, frags.values()))} fragments")
    log("fragments per colour:", {c: len(v) for c, v in sorted(frags.items())})
    threads = [sc.Thread(A.lab2rgb(c), f"c{i + 1}") for i, c in enumerate(cols)]
    blocks, pos = [], None
    for ci in sorted((c for c in frags if frags[c]), key=lambda c: rank[c]):  # speck dropping may empty a thread
        items = [G.piece(G.run_stitches(q, rng, 1.8, 3.0), "fill", True) for q in frags[ci]]
        seq = order_clusters(items, pos)
        pos = seq[-1]["pts"][-1]
        blocks.append(dict(color=ci, groups=[items], seq=seq, plain_max=1.5, edge=None))
    log("routing", sum(len(b["seq"]) for b in blocks), "pieces")
    owner = np.full((gh, gw), -1, np.int16)
    for ci in sorted(frags, key=lambda c: rank[c]):  # topmost colour wins
        for q in frags[ci]:
            cv2.polylines(owner, [np.round(q * GPPM - 0.5).astype(np.int32).reshape(-1, 1, 2)], False, int(ci), 2)
    inside = cv2.dilate(mask_g.astype(np.uint8), np.ones((11, 11), np.uint8)) > 0
    lab_s = cv2.GaussianBlur(lab_g[ny, nx], (0, 0), 0.5 * GPPM)
    rstats = route_owned(blocks, owner, rank, inside, cov, lab_s, C)
    log("routing:", {k: round(v, 1) for k, v in rstats.items()})
    design = G.emit(blocks, W, H, threads)
    cc = [c.color for c in design.cmds if c.op == sc.COLOR_CHANGE]
    assert len(cc) == len(set(cc)), f"a colour is sewn in more than one block: {cc}"
    m = sc.metrics(design)
    assert m["too_long"] == 0, m["too_long"]
    def stack_p99(keep):
        st_ = np.zeros((int(H * 10) + 1, int(W * 10) + 1), np.uint16)
        for x0, y0, x1, y1, col, tag, _ in sc.segments(design):
            if keep(tag):
                m_, (ox, oy) = sc._line_box(x0, y0, x1, y1, 10.0, 4, *st_.shape)
                st_[oy:oy + m_.shape[0], ox:ox + m_.shape[1]] += m_
        return int(np.percentile(st_[st_ > 0], 99)) if st_.any() else 0
    m["stack_p99_breakdown"] = dict(fill=stack_p99(lambda t: t == "fill"), no_travel=stack_p99(lambda t: t != "travel"),
                                    no_connectors=stack_p99(lambda t: t not in ("travel", "connector")))
    mk = cv2.resize(mask.astype(np.uint8), (int(W * 10) + 1, int(H * 10) + 1), interpolation=cv2.INTER_NEAREST)
    mk = cv2.erode(mk, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))) > 0
    m.update(G.extra_metrics(list(sc.segments(design)), H, W, np.zeros((1, 1)), s, mk))  # base's visibility metrics
    by_tag = {}
    for x0, y0, x1, y1, _, tag, _ in sc.segments(design):
        by_tag[tag] = by_tag.get(tag, 0.0) + math.dist((x0, y0), (x1, y1))
    m["thread_mm_by_tag"] = {k: round(v, 1) for k, v in sorted(by_tag.items())}
    out = args.out
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    sc.render(design, out + "_render.png")
    sc.write_emb_svg(design, out + ".emb.svg", name=os.path.basename(out))
    m.update(palette=dict(k=K, extra=extra, threads=[dict(name=t.name, rgb="#%02X%02X%02X" % t.rgb) for t in threads]),
             pull_compensation=comp_log, routing={k: round(v, 1) for k, v in rstats.items()},
             runtime_s=round(time.time() - t0, 1))
    json.dump(m, open(out + "_metrics.json", "w"), indent=1)
    print(json.dumps({k: v for k, v in m.items() if k != "pull_compensation"}, indent=1))


if __name__ == "__main__":
    main()
