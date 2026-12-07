"""Photo analysis for the hand-stitch spike: generic subject mask, ridge lines, direction field, texture, palette.

All outputs are in image pixels; generate.py converts to mm with s = width_mm / image_width_px.
"""
from __future__ import annotations

import math

import cv2
import numpy as np
from scipy import ndimage as ndi
from skimage.filters import sato
from skimage.morphology import skeletonize


def lab_of(img_bgr):
    return cv2.cvtColor(img_bgr.astype(np.float32) / 255.0, cv2.COLOR_BGR2Lab)  # L 0..100, a/b ~ -127..127


def subject_mask(img, width_mm):
    """Generic background model (any image, not animal-specific), at 480 px wide.

    1. k-means (k=3) on a 2% border ring in Lab; a border cluster is background-like if it covers >= 20% of the ring
       and >= 60% of its pixels are smooth (local std of L < 1, or out of focus: Laplacian energy < 35th pct).
    2. Background = border-connected smooth pixels within dE76 12 of a background cluster, plus enclosed perfectly
       flat holes of that colour (gaps in flat art, e.g. between rings).
    3. Flat-art scene (>= 2 distinct perfectly flat border colours, none >= 60% of the ring) or background < 6% of
       the image: the whole image is the subject.
    4. Photos: GrabCut refines it (sure bg = step 2, sharp pixels sure fg, blurred probable bg); holes GrabCut cuts
       inside the subject are given back. Keep every subject component >= 20 mm2 (no largest-component rule),
       drop out-of-focus islands, fill only holes < 3 mm2.
    Returns (mask at full resolution, info dict)."""
    h, w = img.shape[:2]
    sm = cv2.resize(img, (480, int(h * 480 / w)), interpolation=cv2.INTER_AREA)
    hh, ww = sm.shape[:2]
    a_px = (width_mm / 480) ** 2
    lab = lab_of(sm)
    L = lab[..., 0]
    mu = cv2.blur(L, (7, 7))
    sd = np.sqrt(np.maximum(cv2.blur(L * L, (7, 7)) - mu * mu, 0))
    g = cv2.cvtColor(sm, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    foc = cv2.GaussianBlur(np.abs(cv2.Laplacian(g, cv2.CV_32F)), (0, 0), 3)
    p35 = np.percentile(foc, 35)
    smooth = (sd < 1.0) | (foc < p35)
    synthetic = np.median(foc) < 1e-3  # flat art: no sensor noise, no blur
    b = max(2, int(0.02 * ww))
    ring = np.zeros((hh, ww), bool)
    ring[:b] = ring[-b:] = True
    ring[:, :b] = ring[:, -b:] = True
    cv2.setRNGSeed(0)
    _, lb, cen = cv2.kmeans(lab[ring].astype(np.float32), 3, None, (3, 50, 0.2), 4, cv2.KMEANS_PP_CENTERS)
    lb = lb.ravel()
    bgc = []
    for c in range(3):
        sel = lb == c
        # a smooth border colour is background-like from 20% of the ring; a defocused one already from 5%
        share = 0.05 if not synthetic and np.mean(foc[ring][sel] < p35) >= 0.6 else 0.2
        if sel.mean() >= share and smooth[ring][sel].mean() >= 0.6:
            bgc.append((cen[c], np.median(foc[ring][sel]) < 1e-3, sel.mean()))
    flats = [c for c in bgc if c[1]]
    whole = (len(flats) >= 2 and max(c[2] for c in bgc) < 0.6
             and all(de76(p[0], q[0]) > 20 for i, p in enumerate(flats) for q in flats[i + 1:]))
    bg = np.zeros((hh, ww), bool)
    fgblur = np.zeros((hh, ww), bool)  # defocused parts kept as foreground (colour matches the sharp subject)
    if bgc and not whole:
        C = np.array([c[0] for c in bgc], np.float32)
        near = np.min(np.linalg.norm(lab[:, :, None, :] - C[None, None], axis=-1), axis=2) < 12
        cand = cv2.morphologyEx((near & smooth).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        _, cl = cv2.connectedComponents(cand, connectivity=8)
        bg = np.isin(cl, np.unique(cl[ring & (cl > 0)])) & (cl > 0)
        if synthetic:  # enclosed holes of background colour in flat art (gaps between rings) are background too
            n, cl, st, _ = cv2.connectedComponentsWithStats((cand.astype(bool) & ~bg).astype(np.uint8), connectivity=4)
            big = np.zeros(n, bool)
            big[1:] = st[1:, cv2.CC_STAT_AREA] * a_px >= 1.5
            bg |= big[cl]
    if not synthetic and not whole:
        # flood fill from the border through pixels that are background-coloured OR out of focus, never across a sharp
        # edge: catches blurred backgrounds of several colours (leaves behind a wing, a grey wall) and keeps subject
        # parts that match the background colour but sit inside a sharp outline (a dark beak on a dark backdrop)
        barrier = cv2.dilate((foc > np.percentile(foc, 85)).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
        elig = foc < p35
        if bgc:
            C = np.array([c[0] for c in bgc], np.float32)
            elig |= np.min(np.linalg.norm(lab[:, :, None, :] - C[None, None], axis=-1), axis=2) < 12
        _, cl = cv2.connectedComponents((elig & ~barrier).astype(np.uint8), connectivity=4)
        flood = np.isin(cl, np.unique(cl[ring & (cl > 0)])) & (cl > 0) & ~bg
        # a defocused part whose colours match the sharp subject is foreground blur (a muzzle, a shoulder): keep it
        sharp = (foc > np.percentile(foc, 80)) & ~bg & ~flood
        if sharp.sum() > 50:
            sp = lab[sharp][np.random.default_rng(0).choice(int(sharp.sum()), min(4000, int(sharp.sum())), replace=False)]
            sc_, _ = _km(sp.astype(np.float32), 6, 0)
            # a defocused part matching the sharp subject's colours is foreground blur (old per-component rule), except a
            # large border-touching part of it that is also tonally flat over 3 mm (L std < 2.2) and blurrier than the
            # subject: a grey wall behind grey fur (husky). A blurred muzzle keeps its light/dark blotches.
            cpx = max(3, int(round(3.0 * 480 / width_mm)))
            mu_ = cv2.blur(L, (cpx, cpx))
            sd_ = np.sqrt(np.maximum(cv2.blur(L * L, (cpx, cpx)) - mu_ * mu_, 0))
            cf_ = cv2.blur(foc, (cpx, cpx))
            fsub = np.median(foc[~bg & ~flood]) if (~bg & ~flood).any() else np.median(foc)
            wall = (sd_ < 2.2) & (cf_ < 0.8 * fsub)
            n_, cl_ = cv2.connectedComponents(flood.astype(np.uint8), connectivity=4)
            for i in range(1, n_):
                sel = cl_ == i
                d_ = np.min(np.linalg.norm(lab[sel][:, None, :] - sc_[None], axis=-1), axis=1)
                if np.mean(d_ < 15) > 0.5:
                    nw, clw, stw, _ = cv2.connectedComponentsWithStats((sel & wall).astype(np.uint8), connectivity=4)
                    big = np.zeros(nw, bool)
                    big[1:] = stw[1:, cv2.CC_STAT_AREA] >= 0.03 * hh * ww
                    big &= np.isin(np.arange(nw), np.unique(clw[ring]))
                    flood &= ~(sel & ~big[clw])
                    fgblur |= sel & ~big[clw]
        if flood.mean() >= 0.03:
            bg |= flood
    if bg.mean() < 0.06:
        whole, bg[:] = True, False
    if bg.any() and not synthetic:  # shortcut: cv2.grabCut has no Dart equivalent; port = own colour-GMM graph cut
        gc = np.full((hh, ww), cv2.GC_PR_FGD, np.uint8)
        gc[foc < p35] = cv2.GC_PR_BGD
        gc[fgblur] = cv2.GC_PR_FGD  # defocused foreground kept by the colour rule (a muzzle) is not re-cut by GrabCut
        gc[bg] = cv2.GC_BGD
        gc[~bg & (foc > np.percentile(foc, 80))] = cv2.GC_FGD
        bgd, fgd = np.zeros((1, 65)), np.zeros((1, 65))
        cv2.setRNGSeed(1)
        cv2.grabCut(sm, gc, None, bgd, fgd, 4, cv2.GC_INIT_WITH_MASK)
        gb = (gc == cv2.GC_BGD) | (gc == cv2.GC_PR_BGD)
        _, cl = cv2.connectedComponents(gb.astype(np.uint8), connectivity=4)
        bg = np.isin(cl, np.unique(cl[bg])) & (cl > 0)
    m = (~bg).astype(np.uint8)
    k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    m = cv2.morphologyEx(cv2.morphologyEx(m, cv2.MORPH_CLOSE, k5), cv2.MORPH_OPEN, k5)
    n, cl, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    keep = np.zeros(n, bool)
    keep[1:] = st[1:, cv2.CC_STAT_AREA] * a_px >= 20
    m = keep[cl]
    if not synthetic and not whole:
        # out-of-focus lobes (bokeh, a blurred leaf joined to the subject by a thin neck) are not subject: split at
        # necks with a ~3 mm opening, then drop parts much blurrier than the main part
        r = max(1, int(round(1.5 / math.sqrt(a_px))))
        op = cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2))
        n2, cl2, st2, _ = cv2.connectedComponentsWithStats(op, connectivity=8)
        if n2 > 2:
            big = 1 + int(np.argmax(st2[1:, cv2.CC_STAT_AREA]))
            fb = np.median(foc[cl2 == big])
            for i in range(1, n2):
                if i != big and np.median(foc[cl2 == i]) < 0.5 * fb:
                    m &= ~(cv2.dilate((cl2 == i).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)
        n, cl, st, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8), connectivity=8)
        keep = np.zeros(n, bool)
        keep[1:] = st[1:, cv2.CC_STAT_AREA] * a_px >= 20
        m = keep[cl]
    holes = ndi.binary_fill_holes(m) & ~m
    n, cl, st, _ = cv2.connectedComponentsWithStats(holes.astype(np.uint8), connectivity=4)
    small = np.zeros(n, bool)
    small[1:] = st[1:, cv2.CC_STAT_AREA] * a_px < 3
    m |= small[cl]
    info = dict(whole_image=bool(whole), background_frac=round(float(bg.mean()), 3), synthetic=bool(synthetic),
                bg_colours=[[round(float(v), 1) for v in c[0]] for c in bgc] if bg.any() else [])
    # smooth upscale (a nearest-neighbour 480 px mask staircases every outline in 0.25 mm steps)
    mf = cv2.GaussianBlur(m.astype(np.float32), (0, 0), 1.0)
    return cv2.resize(mf, (w, h), interpolation=cv2.INTER_LINEAR) > 0.5, info


def highpass2(lab, s):
    """Squared high-pass of L* (minus its 0.2 mm blur): mean over a region's interior = its texture energy.
    Flat art and gradients ~0, blurred background < 1, skin 1-3, fur/feathers 3+."""
    L = lab[..., 0]
    hp = L - cv2.GaussianBlur(L, (0, 0), max(1.5, 0.2 / s))
    return hp * hp


# --- whiskers ------------------------------------------------------------------

_NB = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def trace_skeleton(sk):
    """Break the skeleton at junctions and return pixel polylines [(y, x), ...]."""
    sk = sk.astype(bool)
    cnt = ndi.convolve(sk.astype(np.uint8), np.ones((3, 3), np.uint8), mode="constant") - 1
    sk = sk & ~((cnt >= 3) & sk)  # drop junction pixels -> simple paths
    cnt = ndi.convolve(sk.astype(np.uint8), np.ones((3, 3), np.uint8), mode="constant") - 1
    seen = np.zeros_like(sk)
    h, w = sk.shape
    paths = []
    ends = list(zip(*np.nonzero(sk & (cnt <= 1)))) + list(zip(*np.nonzero(sk)))  # ends first, then loops
    for y, x in ends:
        if seen[y, x]:
            continue
        path = [(y, x)]
        seen[y, x] = True
        while True:
            cy, cx = path[-1]
            nxt = None
            for dy, dx in _NB:
                ny, nx = cy + dy, cx + dx
                if 0 <= ny < h and 0 <= nx < w and sk[ny, nx] and not seen[ny, nx]:
                    nxt = (ny, nx)
                    break
            if nxt is None:
                break
            seen[nxt] = True
            path.append(nxt)
        paths.append(path)
    return paths


def split_sharp(poly, max_turn_deg=30):
    out, cur = [], [poly[0]]
    for i in range(1, len(poly) - 1):
        cur.append(poly[i])
        a, b, c = poly[i - 1], poly[i], poly[i + 1]
        v1, v2 = b - a, c - b
        cosang = float(np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9))
        if cosang < math.cos(math.radians(max_turn_deg)):
            out.append(np.array(cur))
            cur = [poly[i]]
    cur.append(poly[-1])
    out.append(np.array(cur))
    return out


def _link(segs, gap=20.0, max_ang=25.0):
    """Greedily join broken whisker pieces whose ends are close and collinear (closest pair first)."""
    segs = [np.asarray(q, np.float64) for q in segs]
    cosm = math.cos(math.radians(max_ang))

    def unit(v):
        return v / (np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9)

    while len(segs) > 1:
        # ends: for each seg, end 0 = head, end 1 = tail; outward tangent at each end
        P = np.array([[q[0], q[-1]] for q in segs])  # n,2,2
        T = unit(np.array([[q[0] - q[min(2, len(q) - 1)], q[-1] - q[max(0, len(q) - 3)]] for q in segs]))
        Pa, Ta = P.reshape(-1, 2), T.reshape(-1, 2)
        G = Pa[None, :, :] - Pa[:, None, :]  # from end i to end j
        D = np.linalg.norm(G, axis=-1)
        ok = (D <= gap) & ((Ta @ -Ta.T) >= cosm)  # outward tangents must point at each other
        ok &= (D <= 2) | (np.einsum("ijk,ik->ij", unit(G), Ta) >= cosm)
        idx = np.arange(len(Pa)) // 2
        ok &= idx[:, None] != idx[None, :]
        if not ok.any():
            break
        i, j = np.unravel_index(np.argmin(np.where(ok, D, np.inf)), D.shape)
        a, b = segs[i // 2], segs[j // 2]
        a = a if i % 2 else a[::-1]  # make a end at end i
        b = b[::-1] if j % 2 else b  # make b start at end j
        for k in sorted((i // 2, j // 2), reverse=True):
            segs.pop(k)
        segs.append(np.vstack([a, b]))
    return segs


def find_lines(img, mask, s, theta, coh):
    """Thin lines < ~1 mm of either polarity (whiskers, lashes, antennae, hair strands, stems): Sato ridges at mm
    sigmas on L*, skeleton -> polylines, then generic tests per candidate:
    - two-sided profile: the centre differs from BOTH flanks (+-0.6 mm) in the ridge's sign by >= 6 L*, and the flanks
      agree with each other (a step edge between two regions fails), on >= 70% of samples;
    - isolation: a short (< 8 mm) line running with a coherent texture must stand out from the parallel streaks
      around it (fur/feather texture is strand fill); long straight lines (whiskers, stems) are kept;
    - at least one end inside the subject (lines may stick out of it, e.g. whiskers, antennae).
    Returns [(polyline px (x, y) float array, polarity)]."""
    labf = lab_of(img)
    AB = cv2.GaussianBlur(labf[..., 1:], (0, 0), max(1.0, 0.15 / s))
    L = labf[..., 0]
    h, w = L.shape
    dist_out = cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 5) * s
    fl = max(2.0, 0.6 / s)
    out = []
    for dark in (False, True):
        sg = 1 if dark else -1  # centre - flank sign for a dark line is negative
        rid = sato(L / 100.0, sigmas=[max(1.0, 0.12 / s), max(1.5, 0.22 / s)], black_ridges=dark)
        loc = (L - cv2.GaussianBlur(L, (0, 0), 0.8 / s)) * (-sg)
        m = (rid > np.percentile(rid, 96)) & (loc > 4)
        m = cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        pieces = []
        for p in trace_skeleton(skeletonize(m > 0)):
            if len(p) * s < 1.5:
                continue
            pts = np.array([(x, y) for y, x in p], np.float32)
            ap = cv2.approxPolyDP(pts.reshape(-1, 1, 2), 1.0, False).reshape(-1, 2)
            pieces += [q for q in split_sharp(ap, 35) if len(q) >= 2 and np.linalg.norm(q[-1] - q[0]) * s >= 1.0]
        ann_thr = np.percentile(rid, 90)
        Lreg = cv2.GaussianBlur(L, (0, 0), 2.0 / s)
        samp_reg = lambda Q: Lreg[np.clip(Q[:, 1].round().astype(int), 0, h - 1), np.clip(Q[:, 0].round().astype(int), 0, w - 1)]
        for q in _link(pieces, gap=1.2 / s, max_ang=20):
            seg = np.diff(q, axis=0)
            Lq = float(np.sum(np.linalg.norm(seg, axis=1)))
            if Lq * s < 4.0 or np.linalg.norm(q[-1] - q[0]) < 0.8 * Lq:
                continue
            t = np.linspace(0, 1, 32)
            cum = np.concatenate([[0], np.cumsum(np.linalg.norm(seg, axis=1))]) / Lq
            P = np.stack([np.interp(t, cum, q[:, 0]), np.interp(t, cum, q[:, 1])], 1)
            T = np.gradient(P, axis=0)
            T /= np.linalg.norm(T, axis=1, keepdims=True) + 1e-9
            N = np.stack([-T[:, 1], T[:, 0]], 1)

            def samp(Q):
                xi = np.clip(Q[:, 0].round().astype(int), 0, w - 1)
                yi = np.clip(Q[:, 1].round().astype(int), 0, h - 1)
                return L[yi, xi]
            c, l, r = samp(P), samp(P + N * fl), samp(P - N * fl)
            dl, dr = (c - l) * -sg, (c - r) * -sg  # positive when the line is brighter (bright) / darker (dark)
            reg = samp_reg(P)  # and from the wider surroundings (a valley between two bright lines is not a line)
            ok = (dl >= 6) & (dr >= 6) & (np.abs(l - r) <= 0.6 * np.minimum(dl, dr)) & ((c - reg) * -sg >= 5)
            if ok.mean() < 0.7:
                continue
            # flanks of different hue/chroma: the seam where two regions meet (petal overlap, feather edge), not a line
            ab = lambda Q: AB[np.clip(Q[:, 1].round().astype(int), 0, h - 1), np.clip(Q[:, 0].round().astype(int), 0, w - 1)]
            if np.median(np.linalg.norm(ab(P + N * fl) - ab(P - N * fl), axis=1)) > 10:
                continue
            xi = np.clip(P[:, 0].astype(int), 0, w - 1)
            yi = np.clip(P[:, 1].astype(int), 0, h - 1)
            along = np.abs(np.cos(theta[yi, xi] - np.arctan2(T[:, 1], T[:, 0])))
            if Lq * s < 8.0 and np.mean((coh[yi, xi] > 0.5) & (along > math.cos(math.radians(15)))) > 0.6:
                # runs with a coherent texture: keep only if it stands out from the parallel streaks around it
                fl2 = 1.5 / s
                ann = np.concatenate([samp(P + N * fl2), samp(P - N * fl2)])
                xs2 = np.clip(np.concatenate([P[:, 0] + N[:, 0] * fl2, P[:, 0] - N[:, 0] * fl2]).astype(int), 0, w - 1)
                ys2 = np.clip(np.concatenate([P[:, 1] + N[:, 1] * fl2, P[:, 1] - N[:, 1] * fl2]).astype(int), 0, h - 1)
                if np.mean(rid[ys2, xs2] > ann_thr) > 0.25 or np.median(rid[yi, xi]) < 3 * ann_thr:
                    continue
            d0, d1 = dist_out[int(q[0][1]), int(q[0][0])], dist_out[int(q[-1][1]), int(q[-1][0])]
            if min(d0, d1) > 1.0:
                continue
            out.append((q.astype(np.float64), "dark" if dark else "bright", float(np.median(np.minimum(dl, dr)))))
    return out


# --- direction field --------------------------------------------------------------

def direction_field(img, s, sigma=6.0, blur=5.0):
    """Unsigned strand orientation (radians) per pixel + coherence. Structure tensor from raw Sobel; where coherence is
    low the orientation is filled in from nearby coherent texture by normalized convolution (sigma ~4 mm) of
    coh*(cos 2t, sin 2t). No radial/semantic prior, so no starbursts."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    jxx = cv2.GaussianBlur(gx * gx, (0, 0), sigma)
    jxy = cv2.GaussianBlur(gx * gy, (0, 0), sigma)
    jyy = cv2.GaussianBlur(gy * gy, (0, 0), sigma)
    theta = 0.5 * np.arctan2(2 * jxy, jxx - jyy) + np.pi / 2
    coh = np.sqrt((jxx - jyy) ** 2 + 4 * jxy ** 2) / (jxx + jyy + 1e-9)
    c2, s2 = np.cos(2 * theta), np.sin(2 * theta)
    wgt = (coh ** 2).astype(np.float32)
    G = lambda a: cv2.GaussianBlur(a.astype(np.float32), (0, 0), 4.0 / s)
    gw = G(wgt) + 1e-6
    pc, ps = G(wgt * c2) / gw, G(wgt * s2) / gw
    wdat = np.clip((coh - 0.15) / 0.35, 0, 1)
    c2 = cv2.GaussianBlur((wdat * c2 + (1 - wdat) * pc).astype(np.float32), (0, 0), blur)
    s2 = cv2.GaussianBlur((wdat * s2 + (1 - wdat) * ps).astype(np.float32), (0, 0), blur)
    return 0.5 * np.arctan2(s2, c2), coh


# --- palette -------------------------------------------------------------------------

def de76(a, b):
    return np.linalg.norm(np.asarray(a, np.float32) - np.asarray(b, np.float32), axis=-1)


def lab2rgb(lab):
    px = np.array(lab, np.float32).reshape(1, 1, 3)
    bgr = cv2.cvtColor(px, cv2.COLOR_Lab2BGR).reshape(3)
    return tuple(int(round(v)) for v in np.clip(bgr[::-1] * 255, 0, 255))


def _km(pts, k, seed):
    cv2.setRNGSeed(seed)
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.2)
    _, lab, cen = cv2.kmeans(pts, k, None, crit, 4, cv2.KMEANS_PP_CENTERS)
    return cen, float(de76(pts, cen[lab.ravel()]).mean())


def _detail_colours(lab_img, px_mask, cen, s, max_total, far_de=12.0, ring_min=25.0, cap=4):
    """Small salient colours (eye whites, a pink nose, a bindi, lips) are under any pixel-share threshold: find them
    spatially. Pixels > far_de from every centre form components; one >= 0.5 mm2 whose mean differs >= ring_min from
    its 1 mm ring adds its colour (most contrast x size first, at most `cap`). Appends to cen, returns the count."""
    blur = cv2.GaussianBlur(lab_img, (0, 0), max(0.7, 0.1 / s))
    C = np.array(cen, np.float32)
    far = (np.min(np.linalg.norm(blur[:, :, None, :] - C[None, None], axis=-1), axis=2) > far_de) & px_mask
    n, cl, st, _ = cv2.connectedComponentsWithStats(far.astype(np.uint8), connectivity=8)
    r = max(2, int(round(1.0 / s)))
    cand = []
    for i in range(1, n):
        a = st[i, cv2.CC_STAT_AREA] * s * s
        if a < 0.5 or a > 60:  # details only: bigger outlier areas are regions (they left sunflower holes)
            continue
        x0, y0, bw, bh = st[i, :4]
        X0, Y0, X1, Y1 = max(0, x0 - r), max(0, y0 - r), min(cl.shape[1], x0 + bw + r), min(cl.shape[0], y0 + bh + r)
        cm = (cl[Y0:Y1, X0:X1] == i).astype(np.uint8)
        ring = (cv2.dilate(cm, np.ones((2 * r + 1, 2 * r + 1), np.uint8)) > 0) & (cm == 0) & px_mask[Y0:Y1, X0:X1]
        if ring.sum() < 3:
            continue
        sub = lab_img[Y0:Y1, X0:X1]
        c = sub[cm > 0].mean(0)
        d = float(de76(c, sub[ring].mean(0)))
        if d >= ring_min:
            cand.append((d * math.sqrt(a), c))
    added = 0
    for _, c in sorted(cand, key=lambda t: -t[0]):
        if added >= cap or len(cen) >= max_total:
            break
        if min(de76(c, np.array(cen))) > 2 * far_de:  # a new hue, not one more shade (shades left sunflower holes)
            cen.append(c.tolist())
            added += 1
    return added


def palette(lab_img, px_mask, kmin=3, kmax=10, de_target=6.0, outlier_de=14.0, max_total=14, merge_de=5.0, seed=0, s=None):
    """Adaptive palette: smallest K in kmin..kmax with mean dE76 <= de_target, or the elbow (next K improves < 8%). A mean-error rule spends no centre on
    small high-contrast colours (thin black lines, catchlights, a blue iris), so pixels > outlier_de from every
    centre are clustered again and added as threads (total <= max_total). Centres closer than merge_de merge."""
    pts = lab_img[px_mask].reshape(-1, 3)
    rng = np.random.default_rng(seed)
    pts = pts[rng.choice(len(pts), min(len(pts), 60000), replace=False)].astype(np.float32)
    table, chosen, prev = [], None, None
    for k in range(2, kmax + 1):
        cen, err = _km(pts, k, seed)
        table.append((k, round(err, 2)))
        if k > kmin and prev is not None and err > 0.92 * prev[2]:
            chosen = prev[:2]  # elbow: one more colour buys < 8% error (busy scenes: more colours = more islands)
            break
        if k >= kmin and err <= de_target:
            chosen = (k, cen)
            break
        prev = (k, cen, err)
    if chosen is None:
        chosen = (kmax, cen)
    cen = [c for c in chosen[1].tolist()]
    far = pts[np.min(de76(pts[:, None, :], np.array(cen, np.float32)[None]), axis=1) > outlier_de]
    extra = 0
    if len(far) >= max(30, 0.002 * len(pts)):
        for k in range(1, 4):
            ec, err = _km(far, k, seed) if len(far) > k else (far[:1], 0.0)
            if err <= 8 or k == 3:
                break
        for c in ec.tolist():
            if len(cen) < max_total and min(de76(c, np.array(cen))) > 12:
                cen.append(c)
                extra += 1
    if s is not None:
        extra += _detail_colours(lab_img, px_mask, cen, s, max_total)
    cen = sorted(cen, key=lambda c: c[0])  # dark -> light
    merged = []
    for c in cen:
        j = int(np.argmin(de76(c, np.array(merged)))) if merged else -1
        if merged and de76(c, merged[j]) < merge_de:
            merged[j] = ((np.array(merged[j]) + c) / 2).tolist()
        else:
            merged.append(c)
    return merged, table, chosen[0], extra
