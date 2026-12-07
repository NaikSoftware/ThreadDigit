# Invented Approach: Flow-Conforming Boustrophedon Wavefront Thread Painting (FATP)

Implementation: `approaches/invent/gen.py` (CLI-compatible with `base/generate.py`).
Imports `subject_mask`, `direction_field`, `find_lines`, `lab_of`, `lab2rgb`, `de76`, `stitchcore`, and flat-art primitives (`build_regions`, `tatami`, `satin_column`, `concentric`, `satin`, `route`, `emit`) directly from `base/` without editing `base/`.

---

## 1. Approach Summary

The generator automatically branches on `subject_mask(..., width_mm)`'s `synthetic` flag:

### A. Photos & Gradients (`synthetic == False`) — Flow-Conforming Boustrophedon Wavefront Thread Painting
Instead of hard-quantising pixels into opaque colour patches (which posterises photos into flat blobs) or running an isotropic space-filling meander (which loses fur/hair/feather directionality), FATP treats embroidery as **calibrated 2-thread optical mixing sewn as zero-doubling flow-following boustrophedon ribbons**:

1. **Adaptive Gamut-Aware Lab Palette (`smart_palette`)**
   - K-means in CIE Lab (`k = 3..9`, stopping at `mean dE <= 5.2` or elbow `< 5.8%` once `dE <= 7.5`), plus asymmetric dark (1.5th pct, sewn first at 0 trim cost) and bright (98.5th pct) gamut anchors, outlier clustering, and compact chroma/contrast detail colours (`find_detail_colours`, catching irises, catchlights, lips, water droplets, and cheeks missed by global pixel-share k-means).
2. **Strict <= 2-Thread Optical Mixing Decomposition (`decompose_2thread`, 5 px/mm grid)**
   - Every subject pixel is expressed as an optimal sparse convex blend of at most **2 nearby palette threads** in Lab (`span <= 52 dE` with a mild span penalty so adjacent tones mix smoothly without salt-and-pepper dithering).
   - Enforcing strict top-2 sparsity per pixel after 0.20 mm spatial stabilization bounds total expected thread stack to **<= 2.0 layers** everywhere (directly solving control's `stack_p99 = 9..11`), followed by gentle pruning of tiny low-contrast isolated shading flecks on upper layers while preserving all high-contrast details.
3. **Dark-to-Light Sewing Order + Exact Alpha-Compositing Inversion + Closed-Loop Feedback**
   - Given sewing order `0 .. K-1`, exact alpha-compositing inversion (`alpha_k = w_k / remaining_weight`) assigns `alpha = 1.0` to the bottom active thread at each pixel and `alpha = w_top in [0.13, 0.86]` to the top shading thread.
   - Before generating each subsequent layer, a fast 5 px/mm canvas of earlier layers provides closed-loop feedback strictly inside planned support on final-layer pixels, correcting local coverage drift and sealing accidental bare-fabric pinholes.
4. **Multi-Scale Coherent Flow Field (`multiscale_flow`)**
   - Blends fine-scale structure tensor tangents (0.8 mm — fur, hair, feathers, stripes, edges) with normalized-convolution diffused contour flow (1.8 mm diffused over 4.5 mm — smooth skin, petals, cheeks). Low-coherence translucent shading layers add a subtle +/-5..9 deg cross-blend angle so shading threads cross-weave over the base instead of falling into its grooves.
5. **Flow-Conforming Boustrophedon Wavefront Ribbons (`wavefront_ribbons`) — Zero Internal Doubling**
   - Traces density-adaptive RK2 streamlines with calibrated local pitch:
     - Solid cores (`alpha >= 0.82`): tight `0.36 mm` spacing (fabric show < 0.7%).
     - Translucent shading (`alpha < 0.82`): calibrated `0.54 / alpha` spacing (`gamma_s = 0.88`, `gamma_t = 0.72`) to account for physical 0.40 mm thread width + turnaround hops + overlap, eliminating the +4.5..7.5 L systematic brightness bias of naive dark-to-light overpainting.
   - At each strand's exit tip, the wavefront steps sideways (`1.05x..1.32x` local pitch) and traces the adjacent parallel strand **anti-parallel with bounded overhang (<= 1.0 mm)**, snaking back-and-forth across an entire lobe in a **single pass (stack = 1, 0 mm internal doubled travel)**.
   - Random phase staggering (long-and-short 2.0–4.4 mm stitches), jittered boundary stop thresholds (`alpha in [0.10, 0.22]`), and area-scaled pull compensation `comp_mm = clamp(0.1 + 0.015 * sqrt(area_mm2), 0.1, 0.6)` produce organic hand-painted feathered edges.
6. **Stack-Aware Reverse-Order Hybrid Routing (`route_fatp`) + Crisp Top Ridge Lines**
   - Endpoint-chains nearby wavefront ribbons (`<= 4.6 mm`, zero doubling), orders with greedy nearest-endpoint + 2-opt, then routes in reverse sewing order:
     1. Direct short stitch / `along_next` underpath;
     2. Pure hidden `travel` under `later_cover` with stack-spreading cost (`1 + 3.5 * travel_stack`), a hard subject-mask barrier (`mask_ok = mask10 | cover | own`), and area-preserving downsampling;
     3. Hybrid `cover + own` / contrast-scaled flow-aligned `support_conn` with **honest per-segment tagging** (`travel` only where >= 92% covered by later stitches, `connector` elsewhere) and post-acceptance polyline smoothing so visible connectors curve organically instead of forming 45°/90° pixel stair-steps;
     4. Orphan pruning of tiny low-contrast shading shards (`<= 24` vertices) that would otherwise cost a full trim;
     5. Thin high-contrast ridge lines (`A.find_lines`, e.g. whiskers) sewn last as 4-pass root->tip->root corner-pinned `bean` stitches (`bean_pinned`) with cluster root chaining on light muzzle regions.

### B. Flat Art & Geometric Shapes (`synthetic == True`)
Reuses `base/`'s crisp `tatami`, `satin_column`, `concentric`, `satin`, corridor/top line placement, and `route`/`emit`, upgraded with `bean_pinned` so bean needle drops land directly on sharp polyline corners.

---

## 2. Final Evaluation Results (120 mm wide)

Command:
```bash
.venv/bin/python eval_fidelity.py --gen approaches/invent/gen.py --images cat_vibrissae,man,macaw,shapes --out approaches/invent/out
```

### Benchmark 4 Images (Invent vs Control)

| image | de_mean (Ctrl -> Ours) | detail_corr (Ctrl -> Ours) | colors (Ctrl -> Ours) | trims (Ctrl -> Ours) | stitches (Ctrl -> Ours) | share_1_5mm | too_short | too_long | stack_p99 (Ctrl -> Ours) | uncovered_travel_mm (Ctrl -> Ours) |
|---|---|---|---|---|---|---|---|---|---|---|
| `cat_vibrissae.jpg` | 8.68 -> **5.96** (-31%) | 0.407 -> **0.660** (+62%) | 8 -> 9 | 16 -> **13** | 21100 -> **18506** | 0.967 | 0 | 0 | 11 -> **8** | 89.7 -> **73.8** |
| `man.jpg` | 8.96 -> **4.33** (-52%) | 0.757 -> **0.884** (+17%) | 7 -> 7 | 6 -> 14 | 13966 -> **11520** | 0.969 | 0 | 0 | 10 -> **7** | 58.5 -> **25.9** |
| `macaw.jpg` | 11.70 -> **5.71** (-51%) | 0.407 -> **0.836** (+105%) | 6 -> 11 | 8 -> 14 | 21994 -> **21304** | 0.968 | 0 | 0 | 9 -> **7** | 119.2 -> **41.8** |
| `shapes.png` | 6.96 -> **6.90** | 0.885 -> **0.889** | 8 -> 8 | 18 -> **18** | 5672 -> **5670** | 0.943 | 0 | 0 | 8 -> **8** | 4.1 -> **0.0** |

Runs per colour:
- `cat_vibrissae`: `{0: 1, 1: 1, 2: 1, 3: 1, 4: 2, 5: 2, 6: 2, 7: 3, 8: 9}` (4 colours single continuous run; 8 of 13 trims are disjoint brow/right-side whiskers).
- `man`: `{0: 5, 1: 1, 2: 3, 3: 1, 4: 3, 5: 2, 6: 6}` (2 of col 0's trims are physically detached shoulder slivers in `subject_mask`).
- `macaw`: `{0: 3, 1: 1, 2: 1, 3: 3, 4: 1, 5: 4, 6: 1, 7: 6, 8: 1, 9: 1, 10: 3}` (6 of 11 colours single continuous run; 1.27 trims/colour).
- `shapes`: `{0: 1, 1: 2, 2: 3, 3: 5, 4: 1, 5: 1, 6: 1, 7: 12}`.

### Generalization Check (4 Unseen Gallery Images, same parameters, run on v11)

| image | de_mean | detail_corr | colors | trims | stitches | share_1_5mm | too_short | too_long | stack_p99 | uncovered_travel_mm |
|---|---|---|---|---|---|---|---|---|---|---|
| `rose.jpg` | 5.67 | 0.873 | 11 | 21 | 13684 | 0.961 | 0 | 0 | 7 | 60.9 |
| `husky.jpg` | 5.20 | 0.875 | 8 | 14 | 26646 | 0.966 | 0 | 0 | 7 | 107.2 |
| `sunflower.jpg` | 7.61 | 0.904 | 11 | 47 | 13355 | 0.963 | 0 | 0 | 7 | 50.5 |
| `illustration.png` | 3.21 | 0.923 | 10 | 10 | 11138 | 0.899 | 0 | 0 | 5 | 20.9 |

Visual highlights on unseen images: `husky` automatically recovered the ice-blue irises, black pupils, and white catchlights (which `base` lost to dark discs); `rose` preserved crisp white water droplets on velvety red petals; `illustration` stayed razor-sharp with `stack_p99 = 5`.

### Realistic 3D Thread Preview Check (`render3d.py`)
Rendered `cat_vibrissae_3d.png`, `macaw_3d.png`, and `man_3d.png`:
- `macaw_3d.png` reads cleanly as directional thread-painted feathers (smooth orange-to-yellow chest gradient, cobalt wing, emerald crown, bright cheek with dark facial stripes, sculpted beak).
- `man_3d.png` reproduces accurate warm brown skin tone (no pinkish shift), contoured nose/lips/brows/eyes, and clean directional flow.
- `cat_vibrissae_3d.png` shows directional tabby fur, green irises with dark pupils, soft muzzle shading, and crisp white whiskers on top.
- Remaining visual critique from 3D renders: on the top highlight layers of `cat_vibrissae` and `man`, some curved same-colour `own_conn`/`support_conn` connectors remain faintly visible across smooth forehead/cheek zones (a direct trade-off against adding ~10–15 extra trims).

---

## 3. What Worked vs What Failed (Iteration Log)

### What Worked
1. **Strict <= 2-thread Lab optical mixing + alpha-compositing inversion**: Cut photo `de_mean` by 31–52% and lifted `detail_corr` by +17% to +105% while capping theoretical visible stack at 2.0 layers (`stack_p99` fell from `9–11` down to `7–8`).
2. **Flow-Conforming Boustrophedon Wavefront ribbons**: Eliminated internal strand doubling completely (travel fell from ~20 m down to ~1–2 m; stitch counts dropped below control on all 4 images). Fixing two subtle bugs — bounding the anti-parallel turnaround overhang to `<= 1.0 mm` and seeding via sub-pixel Euclidean distance instead of the coarse `cnt` pixel raster — was essential to make waves chain cleanly.
3. **Calibrating translucent shading pitch (`0.54 / alpha` vs `0.36` solid)**: Dark-to-light overpainting initially showed a systematic `+4.5 to +7.5 L` brightness bias despite `< 0.7%` fabric show because 0.40 mm threads + hops + pull-comp overhang over-covered translucent layers by ~35%. Calibrating `w_shade = 0.54 mm` with `gamma_t = 0.72`, removing outward closed-loop dilation, and bounding interior shading overhang dropped `man` `de_mean` from `6.36 -> 4.11` and `cat` from `8.11 -> 5.69`.
4. **Routing fixes that cut trims from 163–271 down to 13–14**:
   - Hard subject-mask barrier (`mask_ok = mask10 | cover | own`) in `stack_aware_travel` so routes hug concave borders (beak, shoulder/collar) instead of cutting across background and getting rejected; including `cover | own` fixed false rejections caused by pull-compensated rim endpoints sitting 0.5 mm outside raw `mask10`.
   - Area-preserving downsampling (`cv2.INTER_AREA > 0`) instead of `[::f, ::f]` slicing, which had severed thin 1–2 px `cover`/`own` bridges on long routes.
   - Hybrid `cover + own` routing with honest per-segment `travel`/`connector` tagging and post-acceptance smoothing (kept hidden travel centered under `cover` while removing 45°/90° pixel kinks from visible connectors).
   - Pruning tiny low-contrast orphan shading shards (`<= 24` pts) that would otherwise trigger a full trim.

### What Failed (and Was Reverted)
1. **Endpoint-only chaining without ribbon merging / hybrid routing (v1)**: Produced great fidelity (`de_mean = 4.61..6.74`) but left ~200 ribbons per layer -> `163–271` trims.
2. **DFS side-branch doubling with Douglas-Peucker underpath shortcuts (v2)**: Cut trims 6x (`26–54`), but Douglas-Peucker chords cut across sparse gaps -> `uncovered_travel_mm` exploded to `1105–2190 mm`, and DFS added +10k doubled stitches (`stack_p99` rose to 10–12).
3. **Eulerian Chinese-Postman tour over collapsed multi-strand ribbons (v3) and over 7,700 short strands (v4)**: Doubling a 150 mm zigzag ribbon edge in a T-join created `13–24 m` of internal travel (`stack_p99 = 10–13`). Even on single strands, noisy pixel-level alpha without top-2 sparsity produced too many short shards and `8–21 m` of Euler travel.
4. **Scattered-first sewing order on dark details (v2)**: Put dark shadows/hair/stripes last where sparse alpha fragmented them into 10–15 runs with no later layer to hide travel; dark-to-light order consistently beat it on trims.
5. **Pre-acceptance connector smoothing (v12)**: Smoothing `route_path_grid` before `decide_conn` shifted hidden travel ~0.4 mm off narrow `cover` lines and added +5–8 trims; moving smoothing to *post-acceptance* on visible `own_conn`/`support_conn` only kept trims low (`13 / 14 / 14`) while keeping `uncovered_travel_mm` low (`73.8 / 25.9 / 41.8`).

---

## 4. Dart Port Notes

Almost the entire FATP pipeline is plain typed-array math (`Float32List` / `Uint8List`):
- **Direct Dart port (no native deps)**: `smart_palette` (k-means++ + quantiles + BFS connected components), `multiscale_flow` (3×3 Sobel + separable Gaussian blur + `atan2`), `decompose_2thread` (pair loop over <= 55 pairs on 5 px/mm grid), `wavefront_ribbons` (RK2 integration + spatial hash grid), `chain_ribbons_zero_double` + `order_ribbons` (union-find + 2-opt), `bean_pinned`, `emit_fatp`.
- **Isolated library-only calls (inherited from `base/` or `skimage`)**:
  - `A.subject_mask` (`cv2.grabCut` refinement) — port via own colour-GMM graph cut or `opencv_dart`.
  - `A.find_lines` (`skimage.filters.sato`, `skimage.morphology.skeletonize`) — port via 2×2 Hessian eigenvalues + Zhang-Suen thinning (~80 lines Dart).
  - `route_through_array` (in `route_path_grid`) — port via 8-connected Dijkstra / A* on the small local subgrid (~50 lines Dart with binary heap).
  - `cKDTree` — port via simple uniform spatial hash grid (same structure already used inside `wavefront_ribbons`).
