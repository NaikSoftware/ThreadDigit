#!/usr/bin/env python3
"""Layered thread painting: photo -> one shared flow-aligned strand lattice, colour per stitch by error diffusion.

    python gen.py samples/man.jpg --width-mm 120 --out approaches/layered/out/man

Flat art (analysis says `synthetic`) is handed to base/generate.py unchanged. Photos:
1. Jobard-Lefer streamlines (base) at 0.4 mm over the whole subject, on a field that follows fine texture where it is
   coherent and a 6 mm-smoothed field elsewhere (skin, petals).
2. Each streamline is cut into stitches of 1.8-3.6 mm with a random phase (long-short stagger between neighbours);
   a stitch also ends early (>= 1 mm) where the photo colour along the strand changes (edges stay sharp).
3. Palette: base.analysis.palette plus up to 2 threads for photo colours no blend of two threads reaches.
4. Every stitch gets one palette thread by error diffusion in Lab over the stitch neighbourhood graph: neighbouring
   strands of different shades interleave, so the 1 mm average matches the photo (no flat patches, no hard borders).
5. Consecutive same-thread stitches on a strand form a run. Runs of one thread are joined into strand trees by short
   hops (base.strand_forest / euler_tour); a tree with < KEEP_MM of thread takes a neighbouring candidate thread.
   Threads with the most trees are sewn first (their connectors between trees hide under every later thread); the
   few connectors between trees take the least-visible path (contrast-weighted), else a trim.
6. Thin ridge lines (whiskers, lashes) are bean-stitched on top, last (base.find_lines).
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

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "base")
sys.path.insert(0, os.path.abspath(BASE))
import analysis as A  # noqa: E402
import generate as G  # noqa: E402
import stitchcore as sc  # noqa: E402

LO, HI = 1.8, 3.6  # stitch length range of the lattice (mm)
CUT_MIN, CUT_DE = 1.0, 8.0  # a stitch may end early (>= 1 mm) at a colour edge along its strand
FAR_DE, FAR_MM2 = 15.0, 20.0  # palette: add a thread for photo colours > FAR_DE from every two-thread blend over >= FAR_MM2
STICK = 7.0  # dE bonus for keeping the previous stitch's thread on the same strand (longer runs)
ED_SIGMA, ED_R = 0.8, 2.0  # error diffusion neighbourhood (mm)
CAND_DE = 14.0  # a stitch may take any thread within this dE of its nearest thread (shades of one base colour)
KEEP_MM = 80.0  # a strand tree with less thread than this joins a neighbouring thread instead of costing a trim
# (30: man 5 trims dE 4.7; 80: 1 trim dE 5.0; 200: dE 5.5; 1000: 0 trims dE 8.3)
VIS_MM, VIS_FRAC, VIS_CAP, VIS_DE = 2.0, 0.25, 4.0, 25.0  # a connector may show 2 mm + 25% of its length over earlier stitches (a 0.4 mm thread crossing other shades)
DBG = bool(os.environ.get("DBG"))
for _k in ("FAR_DE", "FAR_MM2", "CUT_DE", "CUT_MIN", "LO", "HI", "KEEP_MM", "VIS_CAP", "VIS_DE", "STICK", "VIS_FRAC", "VIS_MM"):  # experiments: env overrides
    if os.environ.get(_k):
        globals()[_k] = float(os.environ[_k])


def blend_field(img, s):
    """Strand angle: fine texture where coherent (fur, hair), a 6 mm-smoothed field where smooth (skin, petals)."""
    theta, _ = A.direction_field(img, s, sigma=max(6.0, 1.2 / s), blur=max(5.0, 1.0 / s))
    coh_f = A.direction_field(img, s, sigma=max(1.5, 0.8 / s))[1]
    c2, s2 = np.cos(2 * theta).astype(np.float32), np.sin(2 * theta).astype(np.float32)
    sm = lambda a: cv2.GaussianBlur(a, (0, 0), 6.0 / s)
    a = cv2.GaussianBlur(np.clip((coh_f - 0.3) / 0.3, 0, 1).astype(np.float32), (0, 0), 1.0 / s)
    return 0.5 * np.arctan2(a * s2 + (1 - a) * sm(s2), a * c2 + (1 - a) * sm(c2)), theta, coh_f


def lattice(mask, theta, s, rng, lab):
    """Shared strand lattice: list of stitch polylines (needle points), one per streamline."""
    lines = G.streamlines(mask, mask, theta, s, G.DSEP, rng)
    lb = cv2.GaussianBlur(lab, (0, 0), max(0.7, 0.15 / s))
    return [cut_at_edges(p, lb, s, rng) for p in lines]


def cut_at_edges(p, lb, s, rng):
    """Needle points along streamline p (points ~0.2 mm apart): random LO..HI stitches with a random phase (long-short
    stagger between neighbours), but a stitch also ends where the photo colour along the strand moves more than
    CUT_DE from the stitch's mean so far (>= CUT_MIN mm): stitch ends land on colour edges (pupil, eyelid, lip line)
    and each stitch can take one thread without averaging across the edge."""
    cum = G.arclen(p)
    if cum[-1] < LO or CUT_DE <= 0:
        return G.run_stitches(p, rng, LO, HI)
    h, w = lb.shape[:2]
    c = lb[np.clip((p[:, 1] / s).astype(int), 0, h - 1), np.clip((p[:, 0] / s).astype(int), 0, w - 1)]
    out, i0 = [0], 0
    tgt = rng.uniform(0.35, 1.0) * rng.uniform(LO, HI)
    acc, n = c[0].copy(), 1
    for j in range(1, len(p)):
        L = cum[j] - cum[i0]
        if L >= tgt or (L >= CUT_MIN and np.linalg.norm(c[j] - acc / n) > CUT_DE):
            out.append(j)
            i0, acc, n = j, c[j].copy(), 1
            tgt = rng.uniform(LO, HI)
        else:
            acc += c[j]
            n += 1
    if out[-1] != len(p) - 1:
        if cum[-1] - cum[out[-1]] < 0.6 * LO and len(out) > 1:
            out[-1] = len(p) - 1
        else:
            out.append(len(p) - 1)
    return G.clean(p[out], CUT_MIN)


def diffuse(pieces, T, cand_of, C):
    """Error diffusion over stitches. pieces: list of (line id, a, b); T (n,3) Lab targets. Returns thread per stitch."""
    n = len(pieces)
    mids = np.array([(a + b) / 2 for _, a, b in pieces])
    lens = np.array([max(0.5, float(np.linalg.norm(b - a))) for _, a, b in pieces])
    nbrs = cKDTree(mids).query_ball_point(mids, ED_R)
    Tp = T.copy()
    done = np.zeros(n, bool)
    out = np.zeros(n, int)
    prev_line, prev = -1, -1
    for i in range(n):
        li = pieces[i][0]
        if li != prev_line:
            prev = -1
        cs = cand_of[i]
        d = np.sum((C[cs] - Tp[i]) ** 2, 1)
        if prev >= 0:
            d = d - STICK ** 2 * (cs == prev)
        k = int(cs[np.argmin(d)])
        out[i], done[i] = k, True
        prev_line, prev = li, k
        nb = np.array([j for j in nbrs[i] if not done[j]], int)
        if len(nb):
            wgt = np.exp(-np.sum((mids[nb] - mids[i]) ** 2, 1) / (2 * ED_SIGMA ** 2)) * lens[nb]
            e = (Tp[i] - C[k]) * lens[i]
            Tp[nb] += e[None] * (wgt / wgt.sum())[:, None] / lens[nb][:, None]
            Tp[nb] = T[nb] + np.clip(Tp[nb] - T[nb], -30, 30)
    return out


def ridge_lines(img, mask, s, theta, coh, lab, labs):
    """Thin ridge lines (base.find_lines) -> [(thread, polyline mm)], threads by polarity: a bright (dark) line takes
    the palette thread >= 15 L brighter (darker) than its flanks nearest in a*b*, or one new thread per polarity when
    its lines total >= 30 mm. Root (deeper inside the subject) first."""
    h, w = mask.shape
    Lb = cv2.GaussianBlur(lab[..., 0], (0, 0), max(1.0, 0.15 / s))
    dist_in = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
    groups = {}
    for q, pol, _ in A.find_lines(img, mask, s, theta, coh):
        cq = G.arclen(q)
        P = G.at(q, cq, np.linspace(0, cq[-1], 24))
        nb = np.stack([lab[np.clip(P[:, 1].astype(int) + dy, 0, h - 1), np.clip(P[:, 0].astype(int) + dx, 0, w - 1)]
                       for dy in (-1, 0, 1) for dx in (-1, 0, 1)], 1)
        pick = np.argmax(nb[..., 0], 1) if pol == "bright" else np.argmin(nb[..., 0], 1)
        ext = nb[np.arange(len(P)), pick]
        c = ext[np.argsort(ext[:, 0])[int((0.9 if pol == "bright" else 0.1) * (len(ext) - 1))]]
        T = np.gradient(P, axis=0)
        T /= np.linalg.norm(T, axis=1, keepdims=True) + 1e-9
        Nn = np.stack([-T[:, 1], T[:, 0]], 1) * (0.6 / s)
        fL = float(np.median([Lb[np.clip((P + sg * Nn)[:, 1].astype(int), 0, h - 1),
                                 np.clip((P + sg * Nn)[:, 0].astype(int), 0, w - 1)] for sg in (1, -1)]))
        d_in = [dist_in[min(h - 1, int(e[1])), min(w - 1, int(e[0]))] for e in (q[0], q[-1])]
        q = q if d_in[0] >= d_in[1] else q[::-1]
        groups.setdefault(pol, []).append((G.smooth_poly(q, max(1.0, 0.3 / s)) * s + s / 2, c, fL, cq[-1] * s))
    out = []
    for pol, items in groups.items():
        sgn = 1 if pol == "bright" else -1
        cmed = np.median([c for _, c, _, _ in items], 0)
        fL = float(np.median([f for _, _, f, _ in items]))
        ok = [k for k in range(len(labs)) if sgn * (labs[k][0] - fL) >= 15]
        k = min(ok, key=lambda k: math.hypot(labs[k][1] - cmed[1], labs[k][2] - cmed[2]) + 0.3 * abs(labs[k][0] - cmed[0])) \
            if ok else None
        if (k is None or A.de76(cmed, labs[k]) > 10) and sum(L for *_, L in items) >= 30:
            labs.append([float(v) for v in cmed])
            k = len(labs) - 1
        if k is not None:
            out += [(k, q) for q, *_ in items]
    return out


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
    h, w = img.shape[:2]
    s = args.width_mm / w
    W, H = args.width_mm, h * s
    mask, minfo = A.subject_mask(img, args.width_mm)
    if minfo["synthetic"]:  # flat art: crisp regions, satin bands and lines are what the base pipeline does well
        log("flat art -> base/generate.py")
        sys.argv = [sys.argv[0], args.image, "--width-mm", str(args.width_mm), "--out", args.out, "--seed", str(args.seed)]
        return G.main()
    rng = np.random.default_rng(args.seed)
    cv2.setRNGSeed(args.seed)
    G.BOUNDS[:] = [W, H]
    lab = A.lab_of(img)
    cols, ktable, K, extra = A.palette(lab, mask, seed=args.seed, s=s)
    labs = [list(map(float, c)) for c in cols]
    added = mix_gaps(lab, mask, s, labs)
    theta, theta_fine, coh = blend_field(img, s)
    log(f"analysis: subject {mask.mean():.2f}, palette K={K} +{extra} +{added} unmixable -> {len(labs)} threads")

    lines = lattice(mask, theta, s, rng, lab)
    pieces = [(li, p[i], p[i + 1]) for li, p in enumerate(lines) for i in range(len(p) - 1)]
    log(f"lattice: {len(lines)} strands, {len(pieces)} stitches")
    # target: the photo at ~0.3 mm, averaged along each stitch
    Tl = cv2.GaussianBlur(lab, (0, 0), max(0.7, 0.3 / s))
    Tw = cv2.GaussianBlur(lab, (0, 0), 1.0 / s)  # candidate shades from the 1 mm neighbourhood
    samp = lambda im, P: im[np.clip((P[:, 1] / s).astype(int), 0, h - 1), np.clip((P[:, 0] / s).astype(int), 0, w - 1)]
    A_ = np.array([a for _, a, _ in pieces])
    B_ = np.array([b for _, _, b in pieces])
    T = np.mean([samp(Tl, A_ + (B_ - A_) * t) for t in (0.2, 0.5, 0.8)], 0)
    C = np.array(labs, np.float32)
    dw = np.linalg.norm(np.vstack([samp(Tw, (A_ + B_) / 2), T])[:, None] - C[None], axis=2)
    dw = np.minimum(dw[:len(T)], dw[len(T):])
    cand_of = [np.nonzero(r <= r.min() + CAND_DE)[0] for r in dw]
    col = diffuse(pieces, T, cand_of, C)
    log("diffusion done")

    shape = (int(H * G.PPM) + 1, int(W * G.PPM) + 1)
    n_area = len(labs)
    line_list = ridge_lines(img, mask, s, theta_fine, coh, lab, labs)
    lmm = {}
    for k, q in line_list:
        lmm[k] = lmm.get(k, 0.0) + float(G.arclen(q)[-1])
    # lines are sewn last, on top; an area thread that carries them moves to the end of the order, worth it only for
    # >= 30 mm of line (one short dark line pinned the darkest area thread last: +15 trims on man)
    line_list = [(k, q) for k, q in line_list if k >= n_area or lmm[k] >= 30.0]
    pinned = sorted({k for k, _ in line_list if k < n_area}, key=lambda k: labs[k][0])
    C = np.array(labs, np.float32)
    order = sorted([k for k in range(n_area) if (col == k).any() and k not in pinned], key=lambda k: labs[k][0]) + \
        [k for k in pinned if (col == k).any()]
    col, moved = merge_small_trees(pieces, col, T, cand_of, C, field=(theta, s))
    order = [k for k in order if (col == k).any()]
    per = runs_of(pieces, col)
    log(f"{moved} stitches of small strand trees moved to a neighbouring candidate thread")
    # pull compensation (user rule: comp_mm grows with element area). A strand end on the subject outline borders
    # fabric: its element is the stitched region (mask component), up to 0.6 mm. An interior run end meets the next
    # thread on the same strand: its element is the run (0.4 mm x length), ~0.1-0.2 mm of overlap.
    ncomp, lblm, stm, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    dist_in = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5) * s
    comp_log = {}
    for k, rs in per.items():
        for r_ in range(len(rs)):
            p_ = rs[r_]
            a_ = float(G.arclen(p_)[-1]) * 0.4
            cs = []
            for e in (p_[0], p_[-1]):
                yi, xi = min(h - 1, int(e[1] / s)), min(w - 1, int(e[0] / s))
                edge = dist_in[yi, xi] <= 0.8 and lblm[yi, xi] > 0
                cs.append(G.comp_mm(stm[lblm[yi, xi], cv2.CC_STAT_AREA] * s * s if edge else a_))
            rs[r_] = push_ends(p_, *cs)
            e = comp_log.setdefault(k, dict(runs=0, area_mm2=0.0, run_comp_mm=G.comp_mm(0), outline_ends=0, outline_comp_mm=0.0))
            e["runs"] += 1
            e["area_mm2"] += a_
            e["run_comp_mm"] = max(e["run_comp_mm"], G.comp_mm(a_))
            for c_, e_ in zip(cs, (p_[0], p_[-1])):
                if c_ > G.comp_mm(a_):
                    e["outline_ends"] += 1
                    e["outline_comp_mm"] = max(e["outline_comp_mm"], c_)
    threads = [sc.Thread(A.lab2rgb(c), f"c{i + 1}") for i, c in enumerate(labs)]
    log(f"runs: { {k: len(v) for k, v in per.items()} }, ridge lines {len(line_list)}")

    blocks, pos = [], None
    lk = sorted({k for k, _ in line_list}, key=lambda k: labs[k][0])
    items = {k: G.fur_items(per[k], "fur", 1.0, (theta, s)) for k in order}
    # threads split into many strand trees first: their connectors between trees hide under every later thread
    # (dark -> light gave man 16 trims, this 7-10); line-carrying threads stay last
    # ties: the thread whose trees need the most hop thread per strand thread (a sparse, sprinkled shade) first, so
    # its hops lie under the denser threads instead of zigzagging on top of them
    def hop_ratio(k):
        hop = sum(d["length"] for it in items[k] for *_, d in it["tree"].edges(data=True) if d["kind"] == "hop")
        return hop / max(1e-6, sum(float(G.arclen(p_)[-1]) for p_ in per[k]))
    order = sorted([k for k in order if k not in pinned], key=lambda k: (-len(items[k]), -hop_ratio(k))) + \
        [k for k in order if k in pinned]
    log("hop ratio per thread:", {k: round(hop_ratio(k), 2) for k in order})
    for k in order:
        blocks.append(dict(color=k, runs=per[k], fixed=[], items=items[k]))
    for k in lk:  # lines on top: line-only threads last; area threads carrying lines are already last
        qs = [G.bean(q, 4) for kk, q in line_list if kk == k and G.arclen(q)[-1] >= 1.5]
        b = next((b for b in blocks if b["color"] == k), None)
        if b is None:
            blocks.append(dict(color=k, runs=[], fixed=qs, items=[]))
        else:
            b["fixed"] = qs
    log("sewing order with strand trees per thread:", {b['color']: len(b['items']) for b in blocks})
    rstats = route_blocks(blocks, shape, np.array(labs, np.float32))
    log("routing:", rstats)
    design = G.emit(blocks, W, H, threads)
    cc = [c.color for c in design.cmds if c.op == sc.COLOR_CHANGE]
    assert len(cc) == len(set(cc)), f"a colour is sewn in more than one block: {cc}"

    m = sc.metrics(design)
    out = args.out
    sc.render(design, out + "_render.png")
    sc.render(design, out + "_debug.png", debug=True)
    sc.write_emb_svg(design, out + ".emb.svg", name=os.path.basename(out))
    rend = cv2.imread(out + "_render.png")
    cv2.imwrite(out + "_compare.png", np.hstack([cv2.resize(img, (rend.shape[1], rend.shape[0]), interpolation=cv2.INTER_AREA), rend]))
    m["stack_p99_breakdown"] = stack_parts(design)
    m.update(palette=dict(k=K, extra=extra, threads=[dict(name=t.name, rgb="#%02X%02X%02X" % t.rgb) for t in threads]),
             pull_compensation=[dict(thread=threads[k].name, **{a: round(b, 3) if isinstance(b, float) else b for a, b in v.items()})
                                for k, v in comp_log.items()],
             routing=rstats, lattice=dict(strands=len(lines), stitches=len(pieces)),
             mask=minfo, runtime_s=round(time.time() - t0, 1))
    json.dump(m, open(out + "_metrics.json", "w"), indent=1, default=str)
    assert m["too_long"] == 0, m["too_long"]
    print(json.dumps({k: v for k, v in m.items() if k not in ("pull_compensation", "mask")}, indent=1, default=str))


def pair_residual(X, C):
    """dE from each Lab row of X to the nearest mix of two threads (what stitch-level blending can reach)."""
    best = np.min(np.linalg.norm(X[:, None] - C[None], axis=2), 1)
    for i in range(len(C)):
        for j in range(i + 1, len(C)):
            v = C[j] - C[i]
            t = np.clip(((X - C[i]) @ v) / (v @ v + 1e-9), 0, 1)
            best = np.minimum(best, np.linalg.norm(X - C[i] - t[:, None] * v, axis=1))
    return best


def mix_gaps(lab, mask, s, labs, far_de=FAR_DE, min_mm2=FAR_MM2, cap=None, max_total=12):
    cap = int(os.environ.get("FAR_CAP", 2)) if cap is None else cap
    """Threads the photo needs but no blend of two palette threads reaches (a green iris, a pink nose): pixels
    > far_de from every pair mix, clustered (k <= 3); a cluster of >= min_mm2 adds its mean colour. Appends to labs."""
    blur = cv2.GaussianBlur(lab, (0, 0), max(0.7, 0.5 / s))
    X = blur[mask]
    step = max(1, len(X) // 80000)
    X = X[::step].astype(np.float32)
    px_mm2 = s * s * step
    added = 0
    for _ in range(cap):
        if len(labs) >= max_total:
            break
        r = pair_residual(X, np.array(labs, np.float32))
        far = X[r > far_de]
        if len(far) * px_mm2 < min_mm2:
            break
        for k in (1, 2, 3):  # fewest clusters that describe the far pixels (a white face + a green crown: 2)
            cen, err = A._km(far, k, 0) if len(far) > k else (far[:1], 0.0)
            if err <= 8:
                break
        lab_ = np.argmin(np.linalg.norm(far[:, None] - cen[None], axis=2), 1)
        n_ = np.bincount(lab_, minlength=len(cen))
        if n_.max() * px_mm2 < min_mm2:
            break
        best = (int(n_.max()), cen[int(np.argmax(n_))])
        labs.append([float(v) for v in best[1]])
        added += 1
    return added


def run_index(pieces, col):
    """Consecutive same-thread stitches on one strand form a run: lists of stitch indices."""
    out, i = [], 0
    while i < len(pieces):
        j = i
        while j + 1 < len(pieces) and pieces[j + 1][0] == pieces[i][0] and col[j + 1] == col[i]:
            j += 1
        out.append(list(range(i, j + 1)))
        i = j + 1
    return out


def runs_of(pieces, col):
    """Run polylines (needle points) per thread."""
    per = {}
    for r in run_index(pieces, col):
        per.setdefault(int(col[r[0]]), []).append(np.vstack([pieces[r[0]][1]] + [pieces[q][2] for q in r]))
    return per


def push_ends(p, c0, c1):
    """Pull compensation: the first / last needle point moves c0 / c1 mm outward along the end tangent."""
    if len(p) < 2:
        return p
    p = p.copy()
    for (i, j), c in (((0, 1), c0), ((-1, -2), c1)):
        d = p[i] - p[j]
        p[i] = p[i] + d / (np.linalg.norm(d) + 1e-9) * c
    return p


def merge_small_trees(pieces, col, T, cand_of, C, field, rounds=8):
    """Each strand tree (base.strand_forest: same-thread runs joined by <= 2.5 mm hops) is one run of the machine;
    every tree after a thread's largest costs a trim. A tree holding < KEEP_MM of thread gives its runs to a thread
    that already has a stitch within 2 mm of them (so they join that thread's tree), the candidate shade closest to
    the photo first, else the closest such neighbour thread within 30 dE. Repeats until nothing moves."""
    col = col.copy()
    mids = np.array([(a + b) / 2 for _, a, b in pieces])
    kd = cKDTree(mids)
    moved = 0
    for _ in range(rounds):
        runs = run_index(pieces, col)
        by = {}
        for r in runs:
            by.setdefault(int(col[r[0]]), []).append(r)
        n0 = moved
        for k, rs in by.items():
            polys = [np.vstack([pieces[r[0]][1]] + [pieces[q][2] for q in r]) for r in rs]
            trees = G.strand_forest(polys, min_hop=1.0, field=field)
            if len(trees) <= 1:
                continue
            members = [sorted({nd[0] for nd in t.nodes}) for t in trees]
            mm = [sum(float(G.arclen(polys[i])[-1]) for i in m) for m in members]
            big = int(np.argmax(mm))
            for ti, m in enumerate(members):
                if ti == big or mm[ti] >= KEEP_MM:
                    continue
                for i in m:
                    r = rs[i]
                    near = {int(col[j]) for q in r for j in kd.query_ball_point(mids[q], 2.0)} - {k}
                    t = T[r].mean(0)
                    de = {c: float(np.linalg.norm(C[c] - t)) for c in near}
                    alt = [c for c in cand_of[r[0]] if c in near] or [c for c in near if de[c] < 30]
                    if alt:
                        col[r] = min(alt, key=de.get)
                        moved += len(r)
        if moved == n0:
            break
    return col, moved


def route_blocks(blocks, shape, C):
    """Orders each block's strand trees (base.order_block) and picks the connectors between them, in reverse sewing
    order so `cover` is what is sewn later. Connector a -> b: <= 1.5 mm plain; else the least-visible path (visibility =
    contrast to the top thread, 0 under later stitches) if it shows <= VIS_CAP; else jump + trim. Tag travel when later stitches hide it, connector when it lies on own thread."""
    pos = None
    for i, b in enumerate(blocks):
        seq = G.order_block([b["items"]], pos) if b["items"] else []
        seq += [dict(pts=G.inside_design(p), tags=["bean"] * len(p), rev=False) for p in chain_fixed(b["fixed"], seq[-1]["pts"][-1] if seq else pos)]
        b["seq"] = seq
        pos = seq[-1]["pts"][-1] if seq else pos
    # top thread per pixel (sewing order) -> how visible a connector of thread k is there: dE to it / VIS_DE, 1 on fabric
    colmap = np.full(shape, -1, np.int16)
    for b in blocks:
        for ch in b["seq"]:
            cv2.polylines(colmap, [G._ipx(ch["pts"]).reshape(-1, 1, 2)], False, int(b["color"]), G.THREAD_PX)
    for _ in range(3):  # slits (< 0.6 mm) between strands take a neighbouring thread: a connector there is not on fabric
        cm1 = (colmap + 1).astype(np.uint8)
        colmap = np.where(colmap < 0, cv2.dilate(cm1, np.ones((3, 3), np.uint8)).astype(np.int16) - 1, colmap)
    stats = dict(plain=0, travel=0, own_travel=0, trim=0, travel_mm=0.0, travel_uncovered_mm=0.0, visible_mm=0.0)
    cover = np.zeros(shape, np.uint8)
    for b in blocks[::-1]:
        lut = np.append(np.clip(np.linalg.norm(C - C[b["color"]], axis=1) / VIS_DE, 0, 1), 1.0).astype(np.float32)
        seq = b["seq"]
        conns = [None] * len(seq)
        G.draw(cover, seq[-1]["pts"])
        for i in range(len(seq) - 2, -1, -1):
            a, bb = seq[i]["pts"][-1], seq[i + 1]["pts"][0]
            d = float(np.linalg.norm(bb - a))
            if d <= 1.5:
                kind, t = "plain", None
            else:
                t, vis = vis_travel(cover, colmap, lut, a, bb)
                P = np.vstack([a, t])
                L = G.arclen(P)[-1]
                if vis > min(VIS_FRAC * L + VIS_MM, VIS_CAP) and d > 3.0:  # before a trim: search the whole design
                    t2, vis2 = vis_travel(cover, colmap, lut, a, bb, mg=1e4)
                    L2 = G.arclen(np.vstack([a, t2]))[-1]
                    if vis2 <= min(VIS_FRAC * L2 + VIS_MM, VIS_CAP) and L2 <= 6 * d + 30:
                        t, vis, P, L = t2, vis2, np.vstack([a, t2]), min(L2, 4 * d + 20)
                if vis <= min(VIS_FRAC * L + VIS_MM, VIS_CAP) and L <= 4 * d + 20:
                    u_later = G.uncovered(cover, P)
                    kind = "travel" if u_later <= 0.05 * L else "soft_travel"
                    stats["travel_mm"] += L
                    stats["visible_mm"] += vis
                    stats["travel_uncovered_mm"] += u_later if kind == "travel" else 0.0
                elif d <= 3.0:
                    kind, t = "plain", None
                else:
                    kind, t = "trim", None
                    if DBG:
                        print("TRIM", b["color"], round(d, 1), round(L, 1), round(vis, 1))
            stats[{"soft_travel": "own_travel"}.get(kind, kind)] += 1
            conns[i + 1] = (kind, t)
            if t is not None:
                G.draw(cover, np.vstack([a, t]))
            G.draw(cover, seq[i]["pts"])
        b["conns"] = conns
    return {k: round(float(v), 1) for k, v in stats.items()}


def vis_cost(cover, colmap, lut, x0, y0, x1, y1):
    return np.where(cover[y0:y1, x0:x1] > 0, 0.0, lut[colmap[y0:y1, x0:x1] + 1])


def path_vis(cover, colmap, lut, P):
    """Visible mm of polyline P: per 0.1 mm sample, 0 under later stitches, else the contrast to the top thread."""
    tot = 0.0
    for p, q in zip(P[:-1], P[1:]):
        L = float(np.linalg.norm(q - p))
        n = max(2, int(L * G.PPM) + 1)
        S = (p + (q - p) * np.linspace(0, 1, n)[:, None]) * G.PPM
        xi = np.clip(S[:, 0].astype(int), 0, cover.shape[1] - 1)
        yi = np.clip(S[:, 1].astype(int), 0, cover.shape[0] - 1)
        tot += L * float(np.where(cover[yi, xi] > 0, 0.0, lut[colmap[yi, xi] + 1]).mean())
    return tot


def vis_travel(cover, colmap, lut, a, b, mg=None):
    """Least-visible path a -> b (straight if that is already hidden), as needle points <= 2.5 mm apart after a."""
    d = float(np.linalg.norm(b - a))
    n = max(1, int(math.ceil(d / G.TRAVEL_MAX)))
    straight = a + (b - a) * (np.arange(1, n + 1) / n)[:, None]
    v = path_vis(cover, colmap, lut, np.vstack([a, straight]))
    if v <= 0.3:
        return straight, v
    mg = max(6.0, 0.8 * d) if mg is None else mg  # room for a detour through hidden pixels
    H_, W_ = cover.shape
    x0, y0 = int(max(0, min(a[0], b[0]) - mg) * G.PPM), int(max(0, min(a[1], b[1]) - mg) * G.PPM)
    x1, y1 = int(min(W_, (max(a[0], b[0]) + mg) * G.PPM)), int(min(H_, (max(a[1], b[1]) + mg) * G.PPM))
    f = max(1, int(math.ceil(math.sqrt((x1 - x0) * (y1 - y0) / 250000))))
    cost = 1.0 + 40.0 * vis_cost(cover, colmap, lut, x0, y0, x1, y1)[::f, ::f]
    ia, ib = G._ipx(a), G._ipx(b)
    st = (min((ia[1] - y0) // f, cost.shape[0] - 1), min((ia[0] - x0) // f, cost.shape[1] - 1))
    en = (min((ib[1] - y0) // f, cost.shape[0] - 1), min((ib[0] - x0) // f, cost.shape[1] - 1))
    path, _ = G.route_through_array(cost, st, en, fully_connected=True, geometric=True)
    P = (np.array(path)[:, ::-1] * f + [x0, y0] + 0.5) / G.PPM
    P[0], P[-1] = a, b
    P = cv2.approxPolyDP(P.astype(np.float32).reshape(-1, 1, 2), 0.15, False).reshape(-1, 2).astype(float)
    P[0], P[-1] = a, b
    t = G.clean(G.subdivide(P, G.TRAVEL_MAX), 1.0)[1:]
    t = t if len(t) else b[None]
    t[-1] = b
    v2 = path_vis(cover, colmap, lut, np.vstack([a, t]))
    return (t, v2) if v2 < v else (straight, v)


def stack_parts(design):
    """stack p99 of subsets (same measure as stitchcore.metrics): what makes the pile-up."""
    H, W = design.height_mm, design.width_mm

    def p99(keep):
        st = np.zeros((int(H * G.PPM) + 1, int(W * G.PPM) + 1), np.uint16)
        for x0, y0, x1, y1, c, tag, _ in sc.segments(design):
            if keep(tag):
                m_, (ox, oy) = sc._line_box(x0, y0, x1, y1, G.PPM, G.THREAD_PX, *st.shape)
                st[oy:oy + m_.shape[0], ox:ox + m_.shape[1]] += m_
        return int(np.percentile(st[st > 0], 99)) if st.any() else 0
    mm = {}
    for x0, y0, x1, y1, c, tag, _ in sc.segments(design):
        mm[tag] = mm.get(tag, 0.0) + math.hypot(x1 - x0, y1 - y0)
    return dict(strands=p99(lambda t: t == "fur"), strands_hops=p99(lambda t: t in ("fur", "hop")),
                without_travel=p99(lambda t: t != "travel"), all=p99(lambda t: True), thread_mm={k: round(v) for k, v in mm.items()})


def chain_fixed(polys, pos):
    """Greedy order for one-way pieces (bean lines start at their root)."""
    left, out = list(polys), []
    while left:
        j = 0 if pos is None else int(np.argmin([np.linalg.norm(p[0] - pos) for p in left]))
        out.append(left.pop(j))
        pos = out[-1][-1]
    return out



if __name__ == "__main__":
    main()
