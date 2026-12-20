# Error-driven stroke placement (`approaches/strokes/gen.py`)

```
.venv/bin/python approaches/strokes/gen.py samples/man.jpg --width-mm 120 --out approaches/strokes/out/man [--fabric-rgb 236,232,224]
.venv/bin/python eval_fidelity.py --gen approaches/strokes/gen.py --images cat_vibrissae,man,macaw,shapes --out approaches/strokes/out
```

Flat art (`subject_mask` says `synthetic`) runs `base/generate.py` unchanged, so shapes equals the control exactly.
Photos take the path below. Everything reusable is imported from `base/`; nothing in `base/` was edited.
One exception: `stitchcore.Design._color` is monkeypatched in gen.py, because it rescanned the command list on every
stitch, which is O(n²) and took about 50 s in `emit` on big colour blocks.

## Approach

1. **Canvas = the evaluator's flat render, simulated.**
   - Grid: 7.5 px/mm. Lab per pixel. Each pixel holds per-colour thread counts, the top colour (sewing order is
     dark → light, so the lightest thread present shows), the total count (stack) and the visible Lab.
   - Objective: squared error of the mask-normalised Gaussian blur (σ 1 mm, Lab), plus 0.5 × the σ 0.6 mm blur on L.
     These are the same blurs `eval_fidelity` uses.
   - The residual and its adjoint (G * (m r / Gm)) are updated locally after every stroke with 4 window blurs.
   - Per-sample stroke gain: linear term −2w·q·d, minus a closed-form self-term w²/(2√π σ)·|d|², minus a per-mm cost.
2. **Strokes.**
   - At each seed (jittered grid, sorted by blurred error), trace a path along the direction field.
   - For every allowed thread, a prefix-sum max-subarray finds the best interval containing the seed, at least Lmin
     long. The best (thread, interval) is laid as running stitches (`base.run_stitches`) if its gain per mm exceeds a
     threshold.
   - Allowed threads ("shade family"): within 8 dE of the best match to the photo blurred at 1 mm. Mixing far-apart
     colours read as noise and lowered detail_corr.
   - Stroke stop: a sample is forbidden for thread k when k is much worse than the best thread *or bare fabric* at the
     0.4 mm-blurred photo. The threshold is 6 dE at strong edges (Lab gradient ≥ 8 dE/mm) and 20 dE in smooth zones.
     Strokes therefore stop at feature edges (eyes, nose, beak) but still mix shades in smooth areas.
   - Stack cap: 2 threads per sim pixel (3 for lines).
3. **Coarse to fine.**
   - Pass 0: 4–14 mm strokes on a 3 mm-smoothed field, 2.5–4.5 mm stitches.
   - Pass 1: 3–9 mm on the fine field.
   - Lines: `analysis.find_lines` ridges (whiskers) become candidate strokes in their own geometry. Polarity picks the
     thread: lighter than the surroundings for a bright line, darker for a dark one. They are accepted even when the
     1 mm blur barely sees them (LINE_TOL).
   - Detail pass: 2–5 mm strokes with 1.2–2.5 mm stitches. Each seed tries the field path plus 8 straight directions,
     and the error picks the direction (pupils, eye contours). Only seeds with blurred error > 3 run.
4. **Error-driven palette.**
   - Start from `analysis.palette`.
   - A pilot of pass 0 runs first. Connected regions still more than 8 dE off over at least 2 mm² add their median
     photo colour as a thread when it is more than 12 dE from every thread and from the fabric (at most +3, ≤ 12 total).
     Then placement restarts.
   - Colours left with less than 40 mm of thread are dropped.
5. **Routing-aware placement (trims).**
   - The hide region of thread k is where k or a later colour shows, or where a visible colour is within 10 dE of k.
     It only grows as strokes are added.
   - Placement: a stroke more than 1 mm from that region pays ISLAND (2e6 gain units, about one trim). Pass 0 pays a
     tenth of that so colours can anchor.
   - `prune`: lightest colour first, each island (connected component of the dilated hide region holding colour-k
     strokes) except the biggest is removed when its removal costs less error than ISLAND. One refill pass follows
     with a wider family (2.5×), so the holes take a connected colour instead of staying fabric.
6. **Chaining one colour into one run** (own router, `chain`; base `route` gave 246 trims on these scattered strokes).
   - Order: greedy nearest stroke end, one hide component at a time. Candidates are field-weighted (cross-flow costs
     ×(1 + 4 sin²φ)).
   - A connector is truly hidden where a later colour shows *or where a stroke of the same colour not yet sewn will
     cover it*. A pending-coverage raster is decremented as strokes are sewn: travel first, then the stroke over it.
   - Fallbacks, in order:
     1. a straight hidden connector;
     2. a route over hidden pixels (cost 1), similar shades (cost 4) and contrasting pixels (cost 30, at most 2 mm),
        trying the 4 nearest candidates and keeping the least visible;
     3. a 3 mm visible route;
     4. a trim.
   - A trim right after a colour change becomes a plain jump.
   - Tags: travel = hidden by later stitches; connector = shows on a similar shade.
   - Pull compensation: each stroke is extended by `comp_mm(area)`, where area is its colour's connected coverage
     component (logged per colour in `_metrics.json`). Emit, tie-ins and the 0.1 mm grid come from `base.emit`.

Dart port: all plain array code. Box/Gaussian blurs, Sobel, prefix sums, a streamline loop, connected components,
a KD-tree (or grid buckets) and a Dijkstra on a grid window (`route_through_array`) are the only library calls
outside numpy and cv2 drawing. Base's `subject_mask` (GrabCut fallback) and `find_lines` (Sato, skeletonize) are
still used.

## Final table (120 mm wide; control in brackets)

| image | de_mean | detail_corr | colors | trims | stitches | share_1_5mm | too_short | too_long | stack_p99 | uncovered_travel_mm |
|---|---|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | **4.36** (8.68) | **0.744** (0.407) | 7 (8) | **9** (16) | 14619 (21100) | 0.896 (0.973) | 0 | 0 | **6** (11) | 39.1 (89.7) |
| man | **4.91** (8.96) | **0.892** (0.757) | 8 (7) | **5** (6) | 10409 (13966) | 0.908 (0.976) | 0 | 0 | **7** (10) | 48.0 (58.5) |
| macaw | **7.02** (11.70) | **0.784** (0.407) | 9 (6) | **7** (8) | 20821 (21994) | 0.898 (0.972) | 0 | 0 | **7** (9) | 102.4 (119.2) |
| shapes | 6.96 (6.96) | 0.885 (0.885) | 8 | 18 | 5672 | 0.942 | 0 | 0 | 8 | 4.1 |

Runtime (solo, this machine): cat 65–85 s, man 65 s, macaw 130 s (120×180 mm, the slowest; over the 2-minute
target). Under parallel load it
was up to 165 s.

Extra photos, not in the control, as a sanity check:

| image | de_mean | detail_corr | colors | trims | stack_p99 |
|---|---|---|---|---|---|
| girl | 4.66 | 0.809 | 8 | 3 | 6 |
| husky | 5.89 | 0.853 | 8 | 6 | 7 |
| sunflower | 9.66 | 0.846 | 9 | 12 | 7 |

The sunflower used to have 129 trims in an early base round.

The trim counts are noisy by about ±3 between runs with small parameter changes (cat 5–9): greedy order and island
pruning interact. The colour count rose against the control (macaw 6 → 9) because of palette growth.

## What worked (measured, mostly on man; de / corr / trims)

- **Matching the simulator to the evaluator.** cv2 thickness 2 at 5 px/mm draws about 3 px, which is 0.6 mm, not
  0.4. The sim thought it had coverage it did not: internal dE 5.4 against eval 6.8 on strokes only. At 7.5 px/mm with
  thickness 2 (3 px = 0.4 mm), internal and eval agree within 0.05.
  Man went from 6.15/0.79 to 5.49/0.83.
- **Shade family** (FAMILY_DE 8): 5.75/0.722 to 5.42/0.772. Mixing a light pink into dark brown made band-pass noise.
- **Hide region including similar shades, plus component-aware chaining:** 403 → 45 → 10 trims.
  Making the trim right after a colour change a plain jump saves up to one trim per colour (man 10 → 2, measured
  together with SIM_DE 15 → 10).
- **Pending own-colour coverage counts as hiding:** connectors are sewn under the colour's own later strokes.
- **Stroke stop at edges** (relative to the best thread or fabric):
  - From no stroke stop to EDGE 15: corr 0.741 → 0.791.
  - Making it gradient-adaptive (6 at edges, 20 in smooth zones): eyes, nose and beak became crisp, cat
    corr 0.60 → 0.74.
- **Detail pass with 8 straight directions:** man 5.49/0.827 → 5.16/0.855.
- **Error-driven palette growth:** man 5.16 → 4.89 (two skin/shirt tones added), macaw 7.15 → 6.90.
- **ISLAND 2e6** (1e6 gives 6–9 trims, 3e6 gives 3–5 but cat corr 0.60 → 0.54).

## What failed / dead ends

- **Base strand forest + Euler tour on these strokes:** 71 trims, 6200 mm of travel and cross-flow hop zigzags.
  Base `route` with strokes as pieces: 246 trims.
- **A hard island penalty in the first pass** (3e5 from the start): dE 5.6 → 10, because colours cannot anchor. Hence
  place freely, then prune and refill.
- **Capping similar-shade connector length** (SOFT_MAX_MM 4 / 2 mm): man trims 5 → 49, cat 5 → 64 / 138. This
  repeats the round-3 lesson: strict visible-connector caps multiply trims.
- **EDGE_DE 6 everywhere:** the best metrics (cat 4.26/0.79, man 5.08/0.91), but the fur came back *posterised*:
  flat patches with hard borders. The edge test turns into nearest-colour quantisation when the threshold is below
  the palette spacing. The metrics reward posterisation, so the look has to be checked by eye.
- **Bigger palette from `analysis.palette`** (de_target 5, outlier 10): no gain; its merge step returned fewer colours.
- **LAM 1.5** (heavier 0.6 mm term): slightly worse on man.
- Gains alone never accept whiskers: a 0.2 mm white hair on grey fur barely moves the 1 mm blur. They needed LINE_TOL.

## Weaknesses / open

- **Visible connectors.** 1700–2700 mm per photo of same-colour connectors lie on similar shades (`routing.
  visible_conn_mm`), the same order as the control's visible connective. In render3d they read as short cross-flow
  "scratches" on top of the strands. The remedy would be to include connectors in the simulation and let later
  colours cover them, but only lighter colours can, so the lightest colours' connectors stay.
- **Fabric is a colour.** The optimiser leaves light fabric showing where the photo is light (Sfumato), so the
  design is tuned to light fabric. `--fabric-rgb 30,30,32` fills those areas with thread instead.
  Tried once on man: 6 trims, stack_p99 7, internal dE 4.93 against a dark fabric, and the render3d dark-fabric
  render reads well. It is not scored, because eval_fidelity assumes light fabric.
- share_1_5mm is 0.90 (control 0.97) and under_1mm is 775–1720. The causes are the detail strokes (1.2–2.5 mm
  stitches) and short connectors. too_short is 0.
- Sunflower petals and other photos with strong internal texture (veins) still look partly posterised: the gradient
  makes the edge stop tight everywhere.
- **Whiskers do not read.** Ridge lines are clipped at the subject mask, so whisker parts over the background are
  dropped. They come out light grey (the lightest thread), and they are sewn inside their colour block, not on top.
  The user's target look features white whiskers on top.
- **Background.** Thread outside the mask (dilated 0.5 mm): cat 0.5 mm, man 2.1 mm, macaw 8.1 mm, husky 3.6 mm, out
  of 25–52 m. That is ≤ 0.02%.
- Cat pupils are weak (grey, not black slits); the man's eye whites are only hinted. stack_max is 13–14
  (stack_p99 6–7).
- Pull compensation per stroke uses the area of the colour region it lies in (0.2–0.6 mm). On short strokes this
  adds visible length that the simulator does not model, part of the 0.25 dE gap between internal and eval scores.
