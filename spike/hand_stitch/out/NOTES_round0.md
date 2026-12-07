# Round 0: photo to hand-like machine stitches

Code: `generate.py` (elements, routing, output; about 860 lines) and `analysis.py` (mask, eyes, nose, whiskers, field
and palette; 352 lines). Both samples run with no hints, all detection automatic. `python3 stitchcore.py` passes.

`--hints` got one scratchpad smoke test (eyes and nose from a json file), and `sources` then says `hints`. Hinted eyes
get only the iris and rim; there is no pupil or catchlight.

## Metrics (seed 7)

| | cat_vibrissae | tabby |
|---|---|---|
| colours (fur K + feature threads) | 8 (K=4 + iris, dark, pink, white) | 9 (K=6, clamped, + iris, dark, pink). See the note below the table. |
| K table (K: mean ΔE76) | 2:7.07 3:5.77 **4:5.06** 5:4.60 6:4.19 | 2:12.4 3:9.5 4:8.0 5:6.9 **6:6.26** (clamp, target 5.5 not reached) |
| stitches | 10 928 | 17 942 |
| trims (target ≤ 1.5×colours) | **13** (limit 12; missed by 1) | **12** (limit 13.5) |
| runs per colour | fur 2/1/4/1, pink 1, iris 2, dark 5, white 5 | fur 1/1/1/2/6, white (fur6 thread) 4, iris 2, dark 3, pink 1 |
| too_long / too_short / under_1mm | 0 / 0 / 0 | 0 / 0 / 0 |
| stitch length min / median / max (mm) | 1.0 / 1.96 / 6.95 | 1.0 / 1.92 / 7.0 |
| travel_mm (underpath + connectors) | 10 279 | 17 698 |
| uncovered_travel_mm | 23.7 (**0.23%**) | 64.8 (**0.37%**) |
| connectors between chunks only: uncovered / travel | 0 / 0 mm | 5.7 / 100 mm (**5.7%**) |
| stack_p99 (stitchcore, everything) | **10** | **11** |
| stack_p99: one fur colour's strands / all fur strands / + hops / all but travel | 3 / 4 / 5 / 7 | 3 / 4 / 6 / 6 |
| visible hops (count, mm, > 1.5 mm) | 1194, 1629 mm, 321 | 2202, 2982 mm, 568 |
| runtime | 26 s | 57 s; 68–130 s on a busy machine. Routing is done by about 13 s; the rest is metrics, stack breakdown and renders. |

**Tabby colours.** fur6 (#EBE7DC) is within ΔE 6 of whisker white, so it is used as the white thread. All of fur6's
pixels fell into islands under 30 mm² and were handed to fur5, so fur6 has no strands. In practice thread 5 carries
only the whiskers and catchlights in off-white, and 5 fur shades are stitched.

**Tabby whiskers.** 10 were found, mostly on the left side of the face.

Pull compensation is logged per element in `*_metrics.json` under `pull_compensation`:
- **Fur:** one value per island of a colour, from 0.20 mm (about 40 mm²) to the 0.6 mm cap (over about 1100 mm²).
- **Satins:** about 0.12–0.19 mm (nose, nostrils, pupils).
- **Irises:** about 0.23 mm.

## What the pipeline does

1. **Mask.** GrabCut at 480 px. Sharp pixels (blurred |Laplacian|) start as probable foreground, blurry ones as
   probable background, a centre ellipse as foreground and the border as background. Rect-init GrabCut swallowed the
   blurry wood behind the cat and took about 40 s.
2. **Eyes.**
   - Iris candidates: HSV with S > 45, hue 25–100, then close, fill and convex hull.
   - Pick the best symmetric pair.
   - Pupil: pixels darker than 0.7 × the iris median inside the iris eroded by 15% of its radius, so the dark limbal ring
     is not counted.
   - Catchlight: the brightest spot.
3. **Nose.**
   - Pink: inside a window placed from the eye geometry, pixels with a* > the fur median + 4 and Lab hue < 60°. Brown
     tabby fur sits at about 75°, so it is excluded.
   - Dark leather and nostrils: dark components that touch the pink part.
   - Nose mask: the hull of both.
4. **Whiskers.**
   - Detect: Sato (σ 1, 1.5) at the 96th percentile, keeping only locally bright pixels. Skeletonize, break at
     junctions, cut at turns over 30°, then join pieces whose ends are close and collinear (gap ≤ 20 px, ≤ 25°).
   - Filter: keep ones ≥ 8 mm, straight (chord ≥ 0.9 × length) and brighter than their surroundings. Drop the ones that
     run along the silhouette (ear rims).
   - Select: the 7 longest per side whose root is near the nose.
5. **Field.**
   - Structure tensor from raw Sobel, σ = 6 px, tangent = 0.5·atan2 + π/2.
   - Where coherence is low, blend in a prior: outward from the nose, circling the eyes. The blending and smoothing are
     done on (cos 2θ, sin 2θ).
6. **Palette.**
   - Fur: Lab k-means, smallest K in 3..6 with mean ΔE76 ≤ 5.5, then merge centres within ΔE 6.
   - Feature threads: iris, dark (L capped at 12), pink and white, merged only with each other.
   - If the white thread is within ΔE 6 of a fur shade, that shade becomes the white thread and its fur is sewn in the
     white block.
7. **Fur regions.**
   - Label each pixel with the nearest shade on a Lab image blurred at σ 1.5, then median-filter the labels (11 px).
   - Islands under 30 mm² go to the nearest bigger region.
   - Close gaps under about 2.5 mm per shade, so nearby patches become one island joined by real strands.
   - Feather: strand tips run up to 1 mm past the region edge.
8. **Strands.**
   - Jobard–Lefer: dsep 0.5 mm, dtest 0.25, RK2 step 0.2 mm, ±7° jitter per strand, root → tip away from the nose.
   - Each strand is extended by comp_mm at both ends.
   - Running stitches of 3–6 mm with a random phase per strand, so needle points between neighbours do not line up.
9. **Fur routing** (the part that cut trims from about 470 to about 13):
   - **Chains.** Strands are linked tip to tip (greedy-edge, each end used once, hop 1.0–1.5 mm first, then up to 2.5 mm).
   - **Tree.** Chains are joined by body hops into one tree per connected component (Zhenyuan 2023 MST idea).
   - **Walk.** Each tree is sewn in one run with Ink/Stitch autoroute. Walk the longest path and DFS into the side
     branches. An edge's first traversal is underpath travel along the strand's own chords (≤ 2.5 mm stitches); its last
     traversal is the visible stitch.
   - **Result.** Underpath travel is covered by construction, which is why `uncovered_travel` is about 0.3%.
10. **Features.**
    - Iris: concentric rings from the outside in, joined into one spiral-like path.
    - Pupil: satin across the major axis, widened to at least 1 mm.
    - Rim: dark double run.
    - Catchlight: four-point white satin, 1.2 × 0.9 mm.
    - Nose: vertical satin in pink, with dark satin on top. The spec asks for a running stitch for the dark parts;
      satin is used instead because the dark lower nose and nostrils are areas, not lines.
    - Whiskers: bean stitch root → tip, then a single run back to the root (4 passes, tip free).
    - White block order is fixed: any late fur (the white-merged shade), then catchlights, then whiskers. Whiskers are
      always sewn last.
11. **Connectors between chunks**, decided in reverse sewing order against an exact "sewn later" raster (same
    rasterisation as `stitchcore.metrics`):
    - **Plain:** ≤ 1.5 mm, or ≤ 3 mm in the white block.
    - **Along:** hop onto the next chunk's own path and travel back along it.
    - **Travel:** routed through `route_through_array` with cost 1 on pixels covered later and 60 on bare fabric, and
      kept if ≤ 10% is uncovered.
    - **Same-colour travel:** spec D.3. Cost 3 on this colour's own stitches, kept if ≥ 92% is hidden, capped at 1.5% of
      all travel.
    - **Otherwise:** jump + trim.
12. **Self-checks:**
    - Each colour is sewn in exactly one block.
    - There are no consecutive JUMPs.
    - `too_long == 0`.
    - No stitch is under 1 mm. Emission skips needle points within 1 mm of the previous one.

## Deviations from SPEC (deliberate, so the next round can revisit them)

- **Visible hops up to 2.5 mm** between strands, against D.1's 1.5 mm.
  - Cat: 321 of 1194 hops are over 1.5 mm. Tabby: 568 of 2202.
  - They read as short cross bars in the fur.
- **D.2 threshold.** A connector counts as travel only if at most 10% of it is uncovered, not the 75%-covered rule.
  Crossing 0.5 mm strand spacing with 0.4 mm thread covers only about 80%, so 75% would blow the 2% uncovered target.
  Same-colour travel (D.3) is allowed under the 1.5% cap, but it was used only once (tabby).
- **Underpath doubling.** A tree walk doubles every side branch. About 70% of the strand length has an underpath
  running stitch beneath its visible stitch (cat: 10.3 m of travel against 11.4 m of visible fur). This is the price
  of about one run per island.
- **dsep is 0.5 mm for every shade.** There are no sparse 0.8–1.5 mm top layers and no underlay. Shades partition the
  area, interleaved by a 1 mm tip overshoot plus the 2.5 mm gap closing.
- **Label smoothing erased the tabby stripes:** median 11 px, 30 mm² island merge and 2.5 mm closing. This trades
  fidelity for trims. The tabby render reads as a light grey-beige cat with a few dark bands, not a striped tabby.
- **Whiskers:**
  - At most 7 longest per side, roots within 0.9 × the eye distance of the nose.
  - Each root is pulled toward its side's pad centre by a synthetic straight segment (fan shape), so root-to-root hops
    are ≤ 3 mm.
  - The synthetic segments plus the ≤ 3 mm visible white connectors show as a white zigzag at the whisker pads (clearly
    visible in `cat_compare.png`).
- **Pupils:**
  - Pupils narrower than 1 mm are widened to 1 mm, not dropped.
  - The cat's slit pupils come out as short bars covering about the upper half of the slit; the lower slit is blue-lit in
    the photo and fails the darkness test.
- **No tie-in or tie-off lock stitches.**
- **Fur stitch lengths are 3–6 mm** (spec C). The updated spec line 5 asks for visible stitches of 1–5 mm. `share_1_5mm`
  is 0.95 overall, but fur strands still reach 6–7 mm.

## Known gaps / next round

1. **Trims.** The cat has 13 against a limit of 12.
   - The remaining trims are mostly structural: dark block 5 runs (nose dark parts, pupil → rim across the iris, eye →
     eye), white block 5 runs (catchlights and the two whisker sides).
   - Fur still breaks into a few components per shade.
   - Tried and reverted: starting each rim loop at the point nearest the needle. Greedy ordering then took rims before
     pupils, and dark runs went up (cat 5 → 6, tabby 3 → 4).
   - Ideas:
     - Order the dark block so the rim and pupil share an entry (fixed order pupil → rim per eye).
     - Sew the catchlights inside the whisker tour.
     - Give inter-island connectors ordering awareness (2-opt on connector cost, not distance).
2. **Hard requirement 5, "Max ~2 full-density layers": not met by the metric.**
   - stack_p99 is 10–11. A single shade's strands are at p99 3 (joints included), all shades at 4.
   - The rest comes from visible hops (traversed twice on side branches: the first pass is travel, the second visible),
     the underpath beneath 70% of strands, and the 4-pass bean whiskers over fur.
   - Levers: fewer side branches (degree-constrained tree, or longer tip-to-tip chains), sparser upper shades, hops
     under the strands.
3. **Tonal fidelity.**
   - Both renders come out lighter and flatter than the photos: fabric shows between 0.5 mm strands, and smoothing
     averages away the fine dark/light hair mix.
   - Try dsep 0.45, sparse dark and highlight top layers (spec C), and less label smoothing once routing can afford the
     islands.
4. **Spec scope changed mid-round.** `SPEC.md` was edited at 00:18 to say "ANY image; technique by generic region
   features, never 'this is a cat'". This round still uses animal-specific detectors (eyes, nose, whiskers, nose-radial
   prior). Mapping them onto the generic classes (narrow band → satin, thin line → bean, compact blob → small satin,
   directional texture → strands, flat → tatami) is the next round's main job. The new stitch-length rules (hard min 0.5,
   typical 1–5 mm) are also not yet applied to fur (still 3–6 mm).
5. **Determinism.** Results are seeded (`--seed`, default 7), but small changes anywhere shift the random stream, and trims
   move by ±2 between runs that differ only slightly (cat: 12–15 across the last edits).
6. **Shared folder.** Another process was writing in this folder during the round: `husky_*` in `out/`, `gallery.py`,
   `render3d.py`, new `samples/*`, and edits to `stitchcore.metrics` (min_len 0.5, `under_1mm`, `share_1_5mm`). None of
   those came from this round.

7. **Not checked.**
   - The `.emb.svg` was not read back by the Dart `EmbSvgReader`. It is written by `stitchcore.write_emb_svg`;
     `docs/emb_svg_format.md` was skimmed read-only, and the layout matches.
   - No real sew-out.

## Dart port notes (spec "Portability")

| Python dependency | Used for | Dart path |
|---|---|---|
| `cv2.grabCut` | animal mask | none in `package:image`; opencv_dart, or replace with a focus/saliency + colour-GMM own implementation |
| `skimage.filters.sato` | whisker ridges | own: Hessian eigenvalues at σ 1–1.5 (separable Gaussian derivatives) |
| `skimage.morphology.skeletonize` | whisker centrelines | own: Zhang–Suen thinning |
| `skimage.graph.route_through_array` | hidden travel routing | own: Dijkstra/A* on a cropped grid (small) |
| `networkx` (`dfs_labeled_edges`, `shortest_path`) | tree tour | own: adjacency lists, iterative DFS, BFS/Dijkstra on a tree |
| `scipy.spatial.cKDTree` | hop candidate pairs | own uniform grid hash (cell = hop radius) |
| `scipy.ndimage.distance_transform_edt` (+ indices) | nearest-region relabel, strand → island | own two-pass EDT or a BFS from region pixels |
| `cv2.kmeans`, morphology, `connectedComponents`, `findContours`, `distanceTransform` | palette, cleanup, iris rings | small own implementations; all standard |
