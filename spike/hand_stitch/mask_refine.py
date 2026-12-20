"""Photo subject mask cleanup on top of base analysis.subject_mask (image features only, any subject).

GrabCut-style colour vote seeded by saliency, then a shape test:
1. Scene colours: k-means of the photo outside the mask. Core colours: k-means of the mask pixels that are most
   distinct from the scene (top half by dE to the scene colours).
2. A mask pixel is scene-like when its 1 mm colour is closer to the scene colours than to the core colours.
3. A scene-like part (connected, >= 3 mm2) is dropped when it hangs off the subject: less than SHARE of its outline
   borders the rest of the subject (a leaf on a stem next to a rose, a shirt wisp under a chin, a green halo along a
   wing). A scene-coloured part embedded in the subject (a dark beak on a dark backdrop, a pupil) borders it widely
   and stays; so does a thin ribbon (mean width < WIDE_MM: the shaded rim of a profile).
4. Rim peel: pixels within RIM_MM of the outside that are clearly coloured backdrop (< 10 dE to it, > 12 dE from every
   subject colour, chroma > 12) go: the blurred halo along a wing, not a shaded face profile.
5. Then anything narrower than MIN_W_MM goes (thin wisps along the outline), and parts < 20 mm2.
Used by generate.py (photo path) and eval_fidelity.py (de_mean_r), so the scorer sees the same subject.
Dart port: k-means, blur, connected components, morphology: plain array code.
"""
from __future__ import annotations

import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "base"))
import analysis as A  # noqa: E402

MIN_W_MM, SHARE, MIN_MM2, OPEN_MM, RIM_MM, WIDE_MM = 3.0, 0.35, 3.0, 1.0, 1.5, 2.5


def _cent(X, k):
    X = X[np.random.default_rng(0).choice(len(X), min(6000, len(X)), replace=False)].astype(np.float32)
    return A._km(X, k, 0)[0]


def refine(img, m, width_mm):
    h, w = m.shape
    s = width_mm / w
    disk = lambda r: cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    m8 = m.astype(np.uint8)
    if m.mean() < 0.97 and (~m).sum() > 2000:
        lab = cv2.GaussianBlur(A.lab_of(img), (0, 0), max(1.0, 0.5 / s))
        bgc = _cent(lab[~m], 6)
        dbg = np.min(np.linalg.norm(lab[..., None, :] - bgc[None, None], axis=-1), -1)
        mp = dbg[m]
        core = _cent(lab[m][mp >= np.median(mp)], 8)
        dco = np.min(np.linalg.norm(lab[..., None, :] - core[None, None], axis=-1), -1)
        scene = scene_raw = (m & (dbg < dco)).astype(np.uint8)
        corem = m & (dbg >= dco)
        scene = cv2.morphologyEx(scene, cv2.MORPH_OPEN, disk(max(1, int(round(OPEN_MM / s)))))  # cuts the blurred rim ring
        n, cl, st, _ = cv2.connectedComponentsWithStats(scene, connectivity=8)
        for i in range(1, n):
            if st[i, cv2.CC_STAT_AREA] * s * s < MIN_MM2:
                continue
            x, y, bw, bh, _ = st[i]
            x0, y0, x1, y1 = max(0, x - 2), max(0, y - 2), min(w, x + bw + 2), min(h, y + bh + 2)
            c = (cl[y0:y1, x0:x1] == i).astype(np.uint8)
            edge = (cv2.dilate(c, np.ones((3, 3), np.uint8)) > 0) & (c == 0)
            subj = (edge & corem[y0:y1, x0:x1]).sum()  # outline against subject-coloured pixels
            bg_ = (edge & ~corem[y0:y1, x0:x1]).sum()  # against background or the scene-coloured rim
            if os.environ.get("MR_DBG"):
                print("scene part", round(st[i, 4] * s * s), "mm2 share", round(subj / max(1, subj + bg_), 2))
            out_ = (edge & ~m[y0:y1, x0:x1]).sum()  # must hang on the outline, never a hole inside the subject
            wid = 2 * c.sum() / max(1, edge.sum()) * s  # mean width (mm): a thin shaded rim ribbon is not a part
            if subj < SHARE * (subj + bg_) and out_ >= 0.1 * (subj + bg_) and wid >= WIDE_MM:
                m8[y0:y1, x0:x1][c > 0] = 0
        # rim peel: scene-coloured pixels within RIM_MM of the outside (blurred background halo along the outline)
        near_out = cv2.distanceTransform(m8, cv2.DIST_L2, 5) * s < RIM_MM
        chroma = np.hypot(lab[..., 1], lab[..., 2])  # a dark neutral rim is the subject's own outline shadow (beak)
        m8[near_out & (dbg < 10) & (dco > 12) & (chroma > 12)] = 0  # clearly backdrop, unlike any subject colour (not a shaded profile)
    r = max(1, int(round(MIN_W_MM / 2 / s)))
    m8 &= cv2.dilate(cv2.morphologyEx(m8, cv2.MORPH_OPEN, disk(r)), disk(r + 1))
    n, cl, st, _ = cv2.connectedComponentsWithStats(m8, connectivity=8)
    keep = np.zeros(n, bool)
    keep[1:] = st[1:, cv2.CC_STAT_AREA] * s * s >= 20
    return keep[cl]
