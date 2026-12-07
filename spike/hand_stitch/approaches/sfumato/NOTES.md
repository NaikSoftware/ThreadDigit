# Sfumato approach (layered running-stitch meanders)

`gen.py` has the same CLI as `base/generate.py`. Flat art goes to base `main()` unchanged, chosen by
`analysis.subject_mask(...)["synthetic"]`. Shapes is therefore identical to the control.

## Algorithm (photos)
1. **Mask and palette.** Base `subject_mask` and `palette`. The palette is sorted dark to light.
2. **Bracketing pair per pixel.** The grid is 0.2 mm.
   - For every pair of threads (i < j), project the pixel's Lab colour onto the segment C_i–C_j. This gives the weight t of the lighter thread.
   - The pair is chosen on squared residuals Gaussian-aggregated over 1 mm (stereo-style cost aggregation).
   - Per-pixel argmin flipped between near-equal pairs and shredded every layer (3100 pieces, 58 trims).
   - t < 0.12 snaps to 0 and t > 0.88 snaps to 1.
   - Outside the mask, Lab is filled from the nearest subject pixel. Without this, the compensated rim line and the blurs pick up background colour.
3. **Layer coverage** (`coverage`). In each pixel's pair, the thread sewn first is a full layer (coverage 1). The later one has coverage equal to its share, on top. Visible shares are then exactly 1-t and t, and at most 2 layers stack. Coverage is blurred 0.3 mm.
4. **Lines.** One set of contour-parallel lines for the whole subject: levels of the signed distance, 0.4 mm apart, which is one thread layer.
   - The outermost level sits `comp_mm(area)` outside the edge. That is the pull compensation, logged per subject component.
   - Thread c sews line k wherever its coverage is greater than `frac(k * golden + phase_c)`. This is a 1-D ordered dither across lines, so local line density equals coverage.
   - Gaps under `MIN_RUN` (1.6 mm) are bridged; runs shorter than that are dropped.
5. **Sewing order: scatter-first.** On a provisional build, count each thread's clusters (fragments linked by gaps of 3 mm or less). The most scattered thread is sewn first, so its connectors can hide under later threads. The most connected is sewn last. Steps 3–4 are then rebuilt for that order.
   - On the last 3 threads, clusters shorter than 25 mm with coverage under 0.7 are dropped. Their full under-layer already covers the fabric.
6. **Ordering and connectors.**
   - Pieces are ordered greedy nearest-end, cluster by cluster.
   - Connectors are routed on a 0.2 mm cost raster (`route_owned`):
     - cost 1 where a later thread is on top;
     - +2.4 on the thread's own lines;
     - +24·(ΔE(thread, photo)/25)² elsewhere, so a visible connector is cheap where it is in tone;
     - 1000 off the subject.
   - The straight segment is used when it is nearly hidden. Otherwise route_through_array, then RDP 0.25 mm, then stitches of 2.5 mm or less.
   - A connector becomes a trim if its contrast-weighted visible length is over 4.5 mm or it is longer than 2d + 6.
   - A connector is tagged `travel` only when stitchcore's exact later-stitch raster covers 95% or more of it; otherwise `connector`. So `uncovered_travel_mm` is honest.
   - Base `emit` writes the commands.

## Final table (`eval_fidelity.py --gen approaches/sfumato/gen.py`, 120 mm, out/)

| image | de_mean | detail_corr | colors | trims | stitches | share_1_5mm | too_short | too_long | stack_p99 | uncovered_travel_mm |
|---|---|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | 5.05 (ctl 8.68) | 0.611 (0.407) | 7 | 3 (16) | 17146 | 0.919 | 0 | 0 | 6 (11) | 8.7 |
| man | 5.32 (8.96) | 0.832 (0.757) | 7 | 8 (6) | 11606 | 0.906 | 0 | 0 | 6 (10) | 8.6 |
| macaw | 7.66 (11.70) | 0.753 (0.407) | 8 | 9 (8) | 18354 | 0.945 | 0 | 0 | 6 (9) | 17.5 |
| shapes | 6.96 (6.96) | 0.885 (0.885) | 8 | 18 (18) | 5672 | 0.942 | 0 | 0 | 8 (8) | 4.1 |

Trims over the 4 images: 38 against the control's 48. Extra visibility metrics come from base `extra_metrics`, reading the `*_metrics.json` files:

| image | visible_connective_mm | max_visible_run_mm |
|---|---|---|
| cat | 2043 (control 2424) | 25 (12.8) |
| macaw | 1833 (3011) | 25 (15.8) |
| man | 1569 (1635) | 38 (7.4) |

Each photo runs in 6–13 s.

Generalisation run, not tuned, trims against round-3 control:

| image | de | r | trims |
|---|---|---|---|
| husky | 6.37 | 0.783 | 14 (9) |
| girl | 5.52 | 0.668 | 3 (5) |
| rose | 8.33 | 0.692 | 11 (12) |
| butterfly | 8.60 | 0.775 | 1 (8) |
| sunflower | 11.79 | 0.745 | 18 (13) |

All stack_p99 were 6. These are the current numbers: speck dropping was already on, and the code was unchanged after it.

## What worked
- **Measuring the ceiling first.** Blending the bracketing pair of the base palette scores de 1.7–5.5 and r 0.96–0.99 against the photo. So the palette was never the limit; the stitch layout was.
- **Line-level ordered dither on fixed contour levels.** It beats the control on de by 3–4 and on detail_corr by 0.08–0.35.
- **Aggregated pair choice.** Coherent layers: pieces 3100 > 2770 on man.
- **Scatter-first order.** Same code, cat/man/macaw:
  - trims: dark-first 32/20/24 > scatter 5/8/8;
  - de: dark-first 6.91/6.37/8.06 > scatter 5.11/5.13/7.78.
- **Speck dropping on the last threads.** Trims 4/10/15 > 3/8/9.
  - It costs man de 5.13 > 5.32. Cat and macaw are unchanged.
  - It can drop catchlight-type details if they belong to a late thread.

- **Honest travel tags.** Uncovered travel 200–450 mm > 6–20 mm.

## What failed (measured, man unless noted)
- **v1 partition, plain greedy and base `route()`:** de 5.69, r 0.84, 265 trims.
- **Own ownership routing with VIS_MAX:** 98 trims at 2 mm, 49 at 3.5 mm, 23 at 6 mm. Ugly visible zigzags.
- **Eikonal variable-spacing lines.** Lines were level sets of the geodesic distance under the metric coverage/0.4. Continuous lines and 757 pieces, but de 7.18, r 0.78 and 35 trims. Chaotic crossing scribble. Removed.
- **Partition (each level slot owned by exactly one thread) with the final routing:**
  - stack 5 instead of 6;
  - otherwise equal or worse: macaw trims 15–18, r about 0.02 lower.
  - Removed.
- **Contrast-weighted connector cost (ΔE thread–photo) plus the 2d + 6 detour cap**, instead of (1-coverage)² and 3d + 20:
  - no measurable effect: trims 29 against 32 in total;
  - connector length and longest visible run unchanged.
  - Kept because it is simpler to reason about.
- **Base-style halo trim** (mask minus rim pixels near the background colour):
  - 1.5 mm / dE 12: cat de 4.80 and man 5.23, but it cut the macaw's beak rim, which is near the background grey: de 8.35, r 0.63.
  - 0.8 mm / dE 8: no gain on cat, macaw de 8.05.
  - Removed.
- **Coverage blur 0.6 mm:** fewer trims on cat, but r −0.05 to −0.07.
- **MIN_RUN 2.0:** cat r 0.668 > 0.601. 1.6 is the compromise.
- **Re-sorting the order iteratively on a "late-cluster" proxy:** man trims 22. The proxy does not predict trims. Reverted.
- **Skipping needle points under 1 mm** (no plain meander-turn stitch): share_1_5mm 0.91 > 0.99, but r −0.03 and de +0.3. Reverted. All stitches are still ≥ 0.5 mm.

## Weaknesses (honest)
- **stack_p99 6, not ≤ 3.** Fill alone is 4–5 in this raster: two layers, plus line seams and joints. Connectors add 1–2. It is still lower than the control's 8–11.
- **Visible connectors.** Short crossings and meander turns are visible, about 1.6–2 m per photo. The longest visible run is 25–38 mm, against the control's 7–16 mm. In the realistic render they show as short dark cross-strokes over the lighter meanders.
- **Lines are contour-parallel to the subject silhouette, not flow-aligned.** Fur and hair do not follow the growth direction. The look is thread painting / sfumato scribble, not strand fur.
  - There is a thin fabric seam on the medial axis, where the contour fronts meet.
- **Halo stitched.** Background-tinted rim pixels inside the raw subject mask are stitched. An olive band runs along the cat's ear edges, where the yellow background blends into grey fur. The rim Lab fill only stops colour bleeding from outside the mask.
- **No line or detail layer.** No whiskers (bean), eye satins or catchlights. Fine detail comes only from the dither at 0.4 mm line resolution.
- **share_1_5mm is 0.91–0.95** (control 0.97). There are 1000–1400 stitches of 0.5–1 mm at meander turns.
- **Trims vary with the image.** man +2 and husky +5 over control; sunflower 18. Sunflower also keeps a weak palette: de 11.8.
- **Coverage assumes independent occlusion.** That is only approximately true, because full and partial layers share the same levels.

## Dart port
Plain array code: the pair projection and Gaussian aggregation, distance transforms, coverage and the golden-ratio dither.

Isolated library calls:
- `measure.find_contours` (marching squares) and `approximate_polygon` (RDP): about 60 lines each.
- `route_through_array`: Dijkstra on a small window.
- `cKDTree` + `connected_components`: grid hash + union-find.
- The rest is base `emit`.
