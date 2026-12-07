# Spike spec: photo → hand-like machine stitches

Implementer reads this, `stitchcore.py`, and `research/*.md` (sourced numbers). Python 3 with numpy, opencv (cv2),
scikit-image, scipy, networkx if installed (else implement what is needed). No new heavy deps (no torch).
All code in this folder. Entry point: `python3 generate.py samples/cat_vibrissae.jpg --width-mm 120 --out out/cat`.

## Hard requirements (from the user — non-negotiable)

1. Output = machine stitches (`stitchcore.Design` command list). Every stitch uses one palette thread. No per-stitch RGB.
2. **Fewer trims is a first-class goal.** Each color is sewn in ONE block (one COLOR_CHANGE per color), and inside it as
   few runs as possible (target 1–2; `metrics()['runs_per_color']`). Connect pieces instead of jump+trim.
3. **Number of colors is adaptive** — chosen from the image by a perceptual criterion, within reason (≈6–14 total).
4. **Pull compensation grows with element size.** Every fill/satin row is extended at both ends along its stitch
   direction by `comp_mm = clamp(0.1 + 0.015 * sqrt(area_mm2_of_its_element), 0.1, 0.6)`; log the per-element values.
5. Physical units are mm. Stitch length (user, 2026-12-07): hard min 0.5 mm, hard max 14 mm (user) — but DST encodes
   at most 12.1 mm per stitch, so the effective hard max is 12.1 mm (split longer ones). Optimal/typical 1–5 mm: aim
   visible stitches at 1–5 mm (fur strands, fill, running), satin spans ≤ ~7 mm, travel/underpath 2–3 mm. Below 1.0 mm
   only where a detail truly needs it (needle is 0.7–0.8 mm; research/ has Melco's per-type minimums).
   Thread width 0.4 mm. Max ~2 full-density layers stacked at any point.

## Scope: ANY image (overrides animal-specific wording below)

The product is not an animal-embroidery program. Animal faces are only the showcase. The same code and parameters must
work on people (portraits, hair, skin, eyes, lips), objects, flowers, flat illustrations/logos and plain geometric
shapes. So technique choice is driven by generic image features, never by "this is a cat":

| Feature of a region / structure | Technique |
|---|---|
| Directional texture (high structure-tensor coherence: fur, hair, grass, feathers, wood) | strand fill along the field: long-short streamline running stitches, dark→light layers |
| Smooth / flat colour area (skin, sky, flat shapes, logos) | fill: tatami or guided/contour fill, with a consistent or shape-following angle; gradients as interleaved sparse layers |
| Narrow band (width ≈ 1–7 mm: stripes, petals, lips, shape borders, eye irises) | satin column across the band |
| Thin line < ~1 mm, bright or dark (whiskers, hair strands, stems, outlines, thin geometric lines) | bean stitch / running line, sewn on top |
| Small compact high-contrast blob (pupils, catchlights, dots, buttons) | small satin / spiral fill, on top |
| Large near-uniform region touching the image border (background) | not stitched (fabric shows) unless the subject is the whole image |

The "eyes / nose / whiskers" rules below are instances of these generic classes (compact detail, narrow band, thin
line), not special detectors. Geometric shapes must come out with crisp edges (pull compensation matters most here).

## Pipeline

**A. Analysis (image px).** Scale `s = width_mm / image_width_px`.
- Animal mask: GrabCut (rect init with margins) + morphological cleanup + largest component. Background is NOT stitched.
- Whiskers: Sato ridge filter (bright ridges, sigmas 1–2) → threshold → skeletonize → trace polylines → keep long, smooth
  ones (≥ 8 mm), simplify. They may extend outside the mask (whiskers stick out) — keep them.
- Eyes: inside the mask, saturated non-gray blobs (e.g. yellow/green/blue irises) → fill holes → pick the 2 best
  roughly symmetric, round components in the upper half. Pupil = dark pixels inside iris. Catchlight = brightest spot.
- Nose: pink/dark compact blob below and between the eyes.
- If auto detection fails, `generate.py --hints hints.json` may supply eye circles / nose polygon. The run log and
  `metrics.json` must say which regions came from hints. Prefer making auto work for both samples.
- Direction field: structure tensor from raw Sobel gx,gy: Jxx=gx², Jxy=gx·gy, Jyy=gy², Gaussian-smooth each (σ≈4–8 px),
  strand tangent θ = 0.5·atan2(2Jxy, Jxx−Jyy) + π/2. Smooth orientation only via (cos2θ, sin2θ). Blend with a growth
  prior (radially outward from the nose, around the eyes) where coherence is low. Sign: tangent points away from the nose
  (root → tip). Everything outside the mask is noise (shallow DOF) — ignore it.

**B. Palette.** K-means in Lab on mask pixels (subsample, seeded). Pick K adaptively (e.g. smallest K with mean ΔE to
nearest centre ≤ threshold, or elbow), fur K ≈ 3–6 shades. Add dedicated colors for iris, pupil/nose-dark, nose pink,
whisker white, catchlight if not already close. Merge colors closer than ΔE ≈ 6. Report K and why.

**C. Elements per region type.**
- **Fur** (the bulk, must look strand-by-strand): per fur color, dark → light. Region of a color = pixels quantized to it,
  dilated slightly so neighbouring shades interleave (jagged, feathered edges, not a hard boundary).
  Stitches are directional strands following the field: evenly spaced streamlines (Jobard–Lefer, dtest=0.5·dsep),
  each streamline sewn as running stitches of random length 3–6 mm (long fur 4–6), needle points staggered between
  neighbouring streamlines so they never line up (long-and-short look). dsep ≈ 0.45–0.6 mm for the base (darkest/most
  common) layer, sparser (0.8–1.5 mm, offset) for lighter top layers and highlights. Small angle jitter per strand.
  Neighbouring streamlines are chained boustrophedon (end of one → start of the next close one) so a region is one run.
  Optional: sparse underlay (≈2 mm rows, ~perpendicular) in the first fur color, sewn first within that color block.
- **Eyes** (on top of fur): iris = concentric/spiral fill or satin following the iris shape (one continuous path),
  pupil = satin across the slit/round pupil (dark), dark rim = running/double run around the iris, catchlight = tiny
  white satin ≥ 1 mm. Drop details narrower than 1 mm.
- **Nose**: satin, roughly vertical stitches across the nose shape; dark nostrils/mouth line as running stitch.
- **Whiskers** (very last): bean stitch (triple run, 2.5–4 mm stitches, ~1.8 on tight curves), root → tip → back to root
  (even number of passes so the tip is free and the needle returns to the muzzle), then the next whisker root nearby.
  Connector between roots ≤ 3 mm may be a visible run; longer → jump+trim. Group by side of the face.

**D. Routing (low trims).** Generate geometry for ALL layers first, then route in sewing order (fur dark→light, nose,
eyes, whiskers; each color once). For each color, order its pieces (greedy nearest endpoint with either end allowed,
then 2-opt if cheap). Connector between consecutive pieces:
1. ≤ 1.5 mm → plain stitch.
2. else if ≥ 75% of its raster is covered by stitches sewn LATER (any color) → `travel` running stitches ≤ 2.5 mm.
3. else route through a cost grid where cells covered later or already sewn in the same color are cheap and bare fabric
   is very expensive (`skimage.graph.route_through_array`), sew it as `travel` if the result is mostly hidden.
4. else jump + trim.
Never emit consecutive jumps. Split any stitch > 12.1 mm.

**E. Output** (in `--out` prefix): `_render.png` (stitchcore.render, 10 px/mm), `_debug.png` (debug=True),
`_compare.png` (photo | render side by side at the same scale), crops `_crop_eye.png`, `_crop_nose.png`,
`_crop_whiskers.png`, `_crop_fur.png` (≈3× zoom of the render with the matching photo crop beside it),
`.emb.svg` (stitchcore.write_emb_svg), `_metrics.json` (stitchcore.metrics + palette K + per-element pull compensation +
which regions were automatic vs hints + runtime). Print the metrics.

## Portability (target is Dart)

The production algorithm will be written in Dart (Flutter app, `package:image`). The spike may use Python, but prefer
building blocks that are portable: plain array math, Sobel/Gaussian, k-means, streamline tracing, graph search you
write yourself or that has a small Dart equivalent. When you use a library-only feature (GrabCut, Sato ridge filter,
skeletonize, route_through_array), keep it isolated in one function and note in NOTES what a Dart port needs
(own implementation, or a native package such as opencv_dart). Don't rely on anything that has no reasonable Dart path.

## Done when

- `python3 generate.py samples/cat_vibrissae.jpg --width-mm 120 --out out/cat` and the same for
  `samples/tabby.jpg --width-mm 120 --out out/tabby` both run (< ~3 min each) with no hints, or hints documented.
- metrics: `too_long == 0`, `uncovered_travel_mm` small (< 2% of travel), runs per color mostly 1–3, trims ≤ ~1.5×colors.
- You looked at the renders yourself (open the PNGs) and they read as an embroidered cat: directional fur strands,
  distinct eyes and nose technique, white bean-stitch whiskers on top.
- `python3 stitchcore.py` still passes. Keep code compact; no premature abstraction. Don't edit `stitchcore.py`'s
  contract (you may fix bugs in it and add helpers).
