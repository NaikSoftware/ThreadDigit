# Hybrid generator (`generate.py`): layered L0 + strokes routing + L1 correction + L2 details

Commands:

```
.venv/bin/python generate.py samples/man.jpg --width-mm 120 --out out/man
.venv/bin/python eval_fidelity.py --gen generate.py --images cat_vibrissae,man,macaw,shapes --out out/hybrid_eval
.venv/bin/python gallery.py
```

The CLI and outputs are the same as before: `.emb.svg`, `_metrics.json`, `_render.png` and `_compare.png`.
- `DBG_RENDER=1` also writes `_conn.png`, with visible connectors in red.
- `gallery.py` now also writes `de_mean` and `detail_corr` (from `eval_fidelity.evaluate`) into `gallery/results.json`
  and the cards.
- Nothing in `base/` or `approaches/` was edited. `generate.py` loads `approaches/layered/gen.py`,
  `approaches/strokes/gen.py` and `approaches/invent/gen.py` by path and reuses their functions.

## Pipeline

Images that `subject_mask` marks as `synthetic` run `base/generate.py main()` unchanged.
`out/hybrid_eval/shapes.emb.svg` is byte-identical to `approaches/control/shapes.emb.svg`; illustration also takes this
path.

The photo path uses one colour block per thread. Thread index equals sewing order, dark to light, and the strokes
simulator composites in that same order.

1. **Palette.** `analysis.palette`, plus layered `mix_gaps` (at most 2 unmixable colours, 12 threads in total).
2. **L2 detection first**, so the details can be carved out of L0. A dark detail sewn in an early block would
   otherwise be buried by the lighter strands sewn after it.
   - **Ridge lines:** layered `ridge_lines`, which uses base `find_lines`, chooses the thread by polarity, and does
     not clip lines at the mask.
     - Each line is sewn as invent `bean_pinned(q, 4)`: needle points on the polyline corners, root to tip to root.
     - A corridor 0.5 mm wide is carved out of the L0 lattice under each line.
   - **Blobs** (`find_blobs`, generic):
     - L* differs from its 1.5 mm surroundings by at least 15. A 0.5 mm opening first cuts a pupil off the thin rim
       around the eye.
     - Area 0.3-12 mm², solidity at least 0.85, elongation at most 8, width at least 0.8 mm, ring contrast at least
       20 dE.
     - Not part of a crowd (2 or more similar blobs within 6 mm).
     - At most 12 per image, the strongest by contrast × √area. Without this cap the sunflower seeds made 80 blobs
       and 21 trims.
     - Stitching: satin across the long axis. A blob under 1.5 mm² gets a single bean stitch, because satin made
       squares out of catchlights.
3. **L0:** the layered lattice (0.4 mm streamlines on `blend_field`, `cut_at_edges`) over `mask − carve`, then Lab
   error diffusion (`diffuse`, CAND_DE 14, STICK 7) as an unmerged pilot.
4. **Line-only threads.** A thread that carries ridge lines but gets less than 3% of the pilot's L0 thread (the
   whisker white) leaves L0's candidates and moves to the front of the sewing order.
   - The root-to-root connectors between lines then hide under every later thread.
   - The carved corridor keeps the lines themselves on top.
   - Cat whisker trims went from 9 to 0.
5. **Palette growth.** strokes `grow_palette` runs on the pilot canvas. Regions more than 8 dE off over at least
   2 mm² add a thread, up to 12 in total. This added the cat's olive iris and a dark beard shade on man.
6. **Pre-compensation** (new). In the simulator, later (lighter) strands overlap earlier ones, so a dark-to-light
   lattice renders 4-7 L* too light: man +6.6 L.
   - Fix: run the diffusion once more with target `T − r1`, where r1 is the pilot's simulated 1 mm residual, then
     `merge_small_trees` (KEEP_MM 80).
   - Man dE went from 5.37 to 4.39.
   - The flat-render mean Lab inside the mask now matches the photo within 0.45 dE on man (it was 2.8 dE, lighter).
     The simulator's `colour_bias_dE` is logged in `_metrics.json`.
   - This fixes the "too light and pink on man" problem.
7. **L1:** strokes `place()` on the canvas seeded with L0 and L2.
   - Only the 3-9 mm pass (1 round) and the 2-5 mm detail pass with 8 straight directions run, with SEED_ERR 3.0,
     the stack cap of 2 counting L0, and ISLAND 2e6, then `prune`.
   - The L2 footprint is blocked (`tot = 200`). L1 had been painting grey over the whiskers, because the line-only
     thread is sewn first.
   - Pull compensation per stroke: `push_ends` with comp_mm of the stroke's area.
8. **Routing:** strokes `chain()` per thread over its L0 runs, L1 strokes and L2 pieces. Connectors are hidden under
   later threads, under the thread's own unsewn pieces, or over a shade within `SIM_DE` = 14 (the same family the
   diffusion may use), at SOFT_COST 4; otherwise a trim.
   - There is no cap on connector length.
   - A straight connector over a similar shade counts only if it runs within 30° of the flow; otherwise chain routes
     it.
   - `hidden_frac` was reimplemented without per-call numpy overhead (529k calls per photo) and checked equal to the
     original on 200 random segments.
9. **Island rounds** (new; these replace the layered euler hops). The router is the judge: the pieces sewn between
   two trims form a group.
   - Every group except the largest of its thread, holding less than 150 mm of thread, is recoloured: its L0 runs
     take a neighbouring candidate shade (layered's `merge_small_trees` rule), and its L1 strokes are dropped.
   - An isolated detail speck under 8 mm is dropped.
   - A thread with less than 80 mm in total and no detail is dissolved.
   - Two rounds run. Threads whose pieces did not change keep their cached route.
   - Cat trims went from 19 to 2. Memroot had recorded that dilated-support island proxies never matched the router,
     which is why the router itself is used.
10. **Output:** base `emit` (tie-ins, 0.1 mm grid). Pull compensation on L0 follows layered's policy: outline ends use
    the comp_mm of the mask component's area, interior run ends the run's own area. It is logged per thread under
    `pull_compensation`.

## Results (120 mm, `out/hybrid_eval/` and `gallery/results.json`)

Scored set, against the best candidate per image (from the judge's re-run):

| image | de_mean | detail_corr | trims | stack_p99 | share_1_5mm | colors | runtime s | best candidate (de / r / trims / stack) |
|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | **4.01** | **0.784** | **2** | 6 | 0.900 | 8 | 57 | strokes 4.36 / 0.744 / 9 / 6 |
| man | **3.71** | **0.914** | 5 | 7 | 0.914 | 11 | 49 | strokes 4.91 / 0.892 / 5 / 7; layered 4.95 / 0.893 / 1 / 8; invent 4.33 / 0.884 / 14 |
| macaw | 6.26 | **0.830** | **3** | 6 | 0.890 | 12 | 109-120 | invent 5.71 / 0.836 / 14 / 8; strokes 7.02 / 0.784 / 7 / 7 |
| shapes | 6.96 | 0.885 | 18 | 8 | 0.942 | 8 | 5 | identical to the control |

Against the acceptance list in the plan:

| criterion | result |
|---|---|
| de (cat / man / macaw ≤ 5.0 / 5.0 / 7.2) | met |
| detail_corr (≥ 0.72 / 0.89 / 0.78) | met |
| trims (≤ 9 / 5 / 7) | met (man 5 is at the limit; trims carry about ±3 noise) |
| stack_p99 ≤ 6 | met on cat and macaw; man is 7 |
| share_1_5mm ≥ 0.95 | missed (0.89-0.91) |
| connective ≤ 1.5 m | missed |
| longest visible run ≤ 10 mm | missed |
| under 120 s | met on cat, man and macaw (macaw 109-120 s); husky is 155 s |
| husky / sunflower trims (8 / 13 against round 3's 9 / 13) | met |
| flat-render mean Lab within 2 dE of the photo (labcheck on `out/<name>.emb.svg`) | met on 7 of 8 photos: cat 0.80, husky 0.67, man 0.45, girl 0.86, macaw 0.87, butterfly 1.25, sunflower 1.87; rose 2.10 is just over |
| shapes byte-identical to the control | met |

All 10 gallery images, from the `gallery.py` run:

| image | de_mean | detail_corr | colors | trims | stitches | share_1_5mm | stack_p99 | visible_connective_mm | colour_bias_dE |
|---|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | 4.01 | 0.784 | 8 | 2 | 14949 | 0.899 | 6 | 2589 | 1.59 |
| husky | 4.19 | 0.915 | 11 | 8 | 26434 | 0.895 | 7 | 4322 | 0.48 |
| man | 3.71 | 0.914 | 11 | 5 | 11459 | 0.913 | 7 | 2056 | 1.27 |
| girl | 4.20 | 0.835 | 8 | 2 | 12441 | 0.900 | 6 | 1995 | 1.75 |
| macaw | 6.26 | 0.830 | 12 | 3 | 21986 | 0.890 | 6 | 3163 | 2.04 |
| rose | 6.73 | 0.800 | 12 | 9 | 14688 | 0.885 | 7 | 2207 | 2.92 |
| butterfly | 6.57 | 0.889 | 9 | 1 | 5234 | 0.891 | 7 | 741 | 3.62 |
| sunflower | 7.78 | 0.866 | 12 | 13 | 14478 | 0.883 | 7 | 2184 | 2.70 |
| shapes (flat) | 6.96 | 0.885 | 8 | 18 | 5698 | 0.938 | 8 | 11 | - |
| illustration (flat) | 3.22 | 0.922 | 10 | 10 | 11146 | 0.897 | 5 | 76 | - |

Against the earlier candidates: layered scored girl 4.91 / 2 trims, husky 5.34 / 13, rose 7.06 / 7 and sunflower
9.09 / 12. The hybrid is better on de for all four, and on trims for husky.

## Did it beat every candidate on its strongest image type?

- **Furry animals (cat, husky):** yes, on de, detail_corr and trims, with stack equal to the best.
- **Portraits (man, girl):** yes on de and detail_corr. Trims tie strokes on man (5). Layered's single trim on man is
  not beaten, but that number moved between 1 and 5 with KEEP_MM.
- **Macaw:** detail_corr is the best of all candidates and trims are the best of the rule-abiding ones. de 6.26 is
  worse than invent's 5.71, but invent gets that with 14 trims and several runs per colour, which breaks the
  one-run-per-colour rule.
- **Flat art:** a tie by construction (base path).

Visually, from the final gallery renders (`gallery/img/*_real.jpg`, `*_zoom.jpg`):
- Strands follow the fur, skin and feather flow, and shades interleave stitch by stitch. Man's lips and nose
  highlight are interleaved strands, not flat patches.
- The cat's whiskers and the man's nostrils show. Man's pupil catchlights are small satin polygons that read as
  slightly flat at zoom. The girl's eye white is a satin patch with a hard edge; it reads as satin, not as fill.
- The cat's olive iris is a thread, but only one eye takes it.

## Not met, with the reason

- **Connective thread (2-4.3 m) and longest visible connective run (25-80 mm).**
  - About 2500 runs per photo each need a connector. At 1.5 m that would allow about 0.6 mm per run.
  - Most of it lies over the thread's own colour or a shade within 14 dE (`routing.visible_conn_mm` is chain's
    "shown over a similar shade" length).
  - Light connectors over darker fur are still visible as fine scratches: cat body, macaw face patch, sunflower
    leaves. `DBG_RENDER=1` connector maps (red) cover these scratches, and an `L1=0` run of sunflower keeps the
    grey-blue leaf scribbles (de 7.78 to 8.18, trims 13 to 14), so they come from routing, not from L1 strokes.
  - Capping a similar-shade connector at 8 mm (SOFT_MAX_MM) cut visible thread by about 20% but raised trims from
    2-5 to 15-16 on cat, man and girl. It was rejected, as the judge predicted.
- **share_1_5mm 0.89-0.91.** About 1000 stitches per photo are 0.5-1 mm "plain" connectors between neighbouring runs.
  - Dropping those needle points (`drop_short`, tried and removed) raised share to 0.98-0.99 but cost 0.22 dE and
    0.02 r on man.
  - Most of them sit at run starts that pull compensation pushed back over the previous run's end, so they are the
    required overlap. Hard minimum 0.5 mm: too_short is 0 everywhere.
- **stack_p99 7 on man, husky, rose, sunflower and butterfly.** Breakdown on man: strands (L0+L1) alone 4, without
  travel 6, everything 7. One more layer comes from hidden travel under later threads.
- **Runtime.** Husky takes 155 s (26k stitches) and macaw 109-120 s. The time goes to `diffuse` and
  `merge_small_trees` (about 16-33 s), L1 placement (about 30 s) and 2-3 routing passes (about 25 s each, mostly
  skimage `route_through_array`).
  - Dropping merge rounds from 8 to 3 did not save time and raised husky trims from 8 to 16.
- **Remaining defects seen in the renders:**
  - Rose has a pale rim and small white satin patches at the subject edge: bright "blobs" are background gaps.
  - Base's halo rule and a rim filter on blobs fixed the rose but changed man's palette (de 3.71 to 4.25) and macaw
    (r 0.83 to 0.67), so both were reverted.
  - Sunflower has grey-blue scribbles on the leaves and a yellow blob patch on a leaf.
  - The cat's left eye has no iris colour. The cat's ears keep the olive background tint that subject_mask
    includes.
  - The macaw head still has no bright green.

## What did not work (measured)

- **Sewing order "most runs first"** (layered's idea), both pre-compensated: man de 4.71 against 4.39 for dark to
  light, and 16 trims against 9. Dark to light was kept.
- **A whole-design route as the last resort before a trim:** no effect. The stranded pieces need 4-5 mm of path over
  a contrasting colour. Removed.
- **SIM_DE 10** (strokes' value): man 7 and cat 4 trims, and worse de. 14 was kept.
- **Applying the line-only test on an absolute 100 mm** of pilot L0: the unmerged pilot leaves stray white stitches,
  the whisker thread stayed last, and cat whisker trims came back (2 to 9). A relative 3% share is used instead.

## Dart port

Everything is numpy-level:
- streamlines and error diffusion over a neighbour list;
- the rasterised simulator with separable Gaussian blurs and prefix-sum max-subarray;
- connected components and moments;
- greedy chaining with a k-d tree (grid buckets are enough).

The library calls stay the ones base already isolates:
- `subject_mask` (GrabCut fallback);
- `find_lines` (Sato, skeletonize);
- `route_through_array` (grid Dijkstra, used by chain and route_hidden);
- cKDTree;
- networkx inside layered's `strand_forest` (MST over strands).

---

# Round 5 (2026-12-07): critic fixes on the hybrid

Before = round-4 outputs snapshotted in `out/before_r5/` (SVGs, metrics, gallery images, `generate.py`), re-scored with
the new evaluator (`out/before_r5/rescore.json`). After = `gallery.py` run with the current code (`gallery/results.json`).
A/B runs (env knobs, 3 images each) are in `out/ab/<variant>/`; runs are deterministic (cat v2 and v3 matched in every
column), so differences between variants are caused by the change and are not noise.

## Changes

1. **Man "salmon skin" (blocker): a presentation problem, not a palette problem.**
   - The photo's skin really is mauve, L* 60-66, a* 13, b* 5-10 (the ICC profile is compact sRGB "c2", so the
     numbers are right). The flat render matched it: the mean Lab inside the mask was within 1 dE, and the skin band
     was within 1 L*.
   - It read as salmon for two reasons. `gallery.py` put man on dark fabric because it judged the centre of the
     photo. And `render3d` mixed 22-55% white into every highlight, which cut chroma from 11.5 to 8.8.
   - Fixes:
     - The fabric now follows the photo's own background lightness: `mask.bg_colours` L* below 50 gives dark fabric.
     - `render3d.py` sheen is weaker: chroma on man went from 8.8 to 9.4, L* is off by -1.5.
     - `gallery.py` imports `render3d` before `eval_fidelity`. `eval_fidelity` puts `base/` first on `sys.path`, so
       the gallery had been rendering with the frozen `base/render3d.py`.
   - Rendered on light fabric, man's skin now reads brown.
   - New gate: `eval_fidelity.lab_gate` compares the mean Lab of photo and flat render per photo-L* band covering at
     least 5% of the mask, and fails when |dL*| > 8. All 10 images pass (max |dL*| 1.5-4.5, shapes 6.3).
2. **Mask cleanup (`mask_refine.py`, new, used by `generate.py` and by `eval_fidelity` as `de_mean_r`).**
   - It is a GrabCut-style colour vote seeded by saliency. Scene colours come from k-means outside the mask. Core
     colours come from the half of the mask pixels most distinct from the scene.
   - A scene-like part is dropped when it is at least 3 mm², at least 2.5 mm wide on average, and less than 35% of
     its outline borders subject-coloured pixels. Examples: the rose's stem and left leaves, man's shirt "wings" and
     the drip.
   - The rim peel removes only coloured backdrop (< 10 dE to the backdrop, > 12 dE from every subject colour,
     chroma > 12). Without that gate it ate the macaw's dark beak outline (detail_corr 0.83 to 0.63) and the girl's
     profile.
   - Then a 3 mm minimum-width filter, and parts under 20 mm² are dropped.
   - All other images barely change.
   - `de_mean` (base mask) rises on man and rose only because the removed area is now bare fabric inside the base
     mask. Compare `de_mean_r`.
3. **Pull compensation (major).**
   - An L0 run end that abuts the next or previous run on the same strand now gets no compensation; the runs share
     the needle hole. An end at a carved detail corridor gets the 0.1 mm minimum, so it cannot bury a whisker.
   - Outline ends keep the mask-component area (0.6 mm). Other interior ends keep the run's own area (0.11-0.13 mm).
   - `pull_compensation` now logs (kind, area mm², comp mm) per element, plus `ends_none`.
   - Using the thread's connected colour region for the remaining interior ends (`COMP_POLICY=2`, the critic's
     suggestion) raised husky dE from 4.18 to 4.40 and trims from 8 to 14, so it is off.
4. **Route cache:** if any cached route was used, the final routing round now re-routes uncached. uncovered_travel is
   still 2.0-2.9% of travel, so the cache was not the cause.
5. **Honest connector metric** (`connective_visibility` in `_metrics.json`).
   - Every connector or travel sample (0.1 mm) not covered by a later real stitch is binned by its contrast with the
     stitch beneath it: <6 / 6-14 / >14 dE / fabric.
   - It also reports `visible_over6_mm` (6-14 + >14 + fabric), the longest run showing more than 6 dE, and
     visible_over6 per thread.
   - stitchcore's `uncovered_travel_mm` still sees only tag `travel`.
6. **gallery.py:** `--jobs 4` runs 4 generator processes in parallel. `runtime_s` was not measured serially this
   round.
7. Experiment knobs kept, all off by default: `STACK_CAP` and `OVER_COST` (stack budget in routing, through a commit
   hook in a copy of strokes `chain()`), `DUMP=1` (pickles tagged segments).

## Before -> after (all 10, 120 mm)

Both columns are re-scored from the `.emb.svg` by the same evaluator: `out/before_r5/rescore.json` and
`out/rescore.json`. `de_mean` is scored inside the base mask. `de_mean_r` and `detail_corr_r` are scored inside the
refined mask, which is the same mask for both columns. The base-mask `de_mean` cannot be compared where the mask
shrank: there the removed area is bare fabric (rose 22.2, man 5.54). The connector columns come from the generator's
`_metrics.json`. `vis6` is visible connective in mm, counted where it shows over 6 dE or lies on fabric. `unc/travel`
is uncovered travel / travel, in mm.

| image | de_mean (base mask) | de_mean_r | detail_corr | detail_corr_r | colors | trims | stitches | share_1_5mm | stack_p99 | vis6 mm | max vis run mm | lab_gate max dL | fabric | unc/travel mm |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | 4.01 -> 4.04 | 4.0 -> 4.03 | 0.784 -> 0.777 | 0.783 -> 0.777 | 8 -> 7 | 2 -> 1 | 14939 -> 14953 | 0.9 -> 0.902 | 6 -> 6 | 1160 | 38.8 | 2.0 | light | 47.9/1965 |
| husky | 4.19 -> 4.26 | 4.19 -> 4.26 | 0.915 -> 0.909 | 0.915 -> 0.909 | 11 -> 11 | 8 -> 9 | 26415 -> 26130 | 0.895 -> 0.893 | 7 -> 7 | 1377 | 9.8 | 2.9 | dark | 120.9/4252 |
| man | 3.71 -> 5.54 | 3.72 -> 4.05 | 0.914 -> 0.885 | 0.917 -> 0.918 | 11 -> 8 | 5 -> 5 | 11443 -> 10335 | 0.914 -> 0.912 | 7 -> 6 | 654 | 17.9 | 1.5 | light | 41.5/1411 |
| girl | 4.2 -> 4.49 | 4.19 -> 4.16 | 0.835 -> 0.752 | 0.836 -> 0.849 | 8 -> 10 | 2 -> 2 | 12431 -> 12132 | 0.901 -> 0.901 | 6 -> 6 | 378 | 4.3 | 1.7 | dark | 30.4/1094 |
| macaw | 6.26 -> 6.28 | 6.26 -> 6.28 | 0.83 -> 0.815 | 0.83 -> 0.815 | 12 -> 12 | 3 -> 4 | 21971 -> 22097 | 0.89 -> 0.892 | 6 -> 6 | 556 | 3.0 | 3.2 | dark | 70.0/2601 |
| rose | 6.73 -> 22.2 | 6.53 -> 6.02 | 0.8 -> 0.487 | 0.801 -> 0.846 | 12 -> 12 | 9 -> 5 | 14667 -> 9769 | 0.886 -> 0.878 | 7 -> 6 | 240 | 9.7 | 3.2 | light | 28.8/1224 |
| butterfly | 6.57 -> 7.22 | 6.53 -> 6.65 | 0.889 -> 0.85 | 0.891 -> 0.907 | 9 -> 9 | 1 -> 1 | 5224 -> 5294 | 0.892 -> 0.888 | 7 -> 7 | 158 | 2.5 | 2.8 | dark | 23.3/983 |
| sunflower | 7.78 -> 9.77 | 7.8 -> 8.98 | 0.866 -> 0.814 | 0.865 -> 0.856 | 12 -> 11 | 13 -> 13 | 14453 -> 14307 | 0.885 -> 0.882 | 7 -> 7 | 472 | 3.6 | 4.5 | dark | 40.6/1985 |
| shapes | 6.96 -> 6.96 | 6.96 -> 6.96 | 0.885 -> 0.885 | 0.885 -> 0.885 | 8 -> 8 | 18 -> 18 | 5672 -> 5672 | 0.942 -> 0.942 | 8 -> 8 | - | - | 6.3 | dark | 4.1/- |
| illustration | 3.22 -> 3.22 | 3.22 -> 3.22 | 0.922 -> 0.922 | 0.922 -> 0.922 | 10 -> 10 | 10 -> 10 | 11126 -> 11126 | 0.899 -> 0.899 | 5 -> 5 | - | - | 2.4 | dark | 20.8/- |

`out/shapes.emb.svg` is still byte-identical to `approaches/control`. On the 4-image scored set (cat, man, macaw,
shapes):

| metric | before (cat / man / macaw / shapes) | after (cat / man / macaw / shapes) |
|---|---|---|
| trims | 2 / 5 / 3 / 18 | 1 / 5 / 4 / 18 |
| de_mean_r | 4.00 / 3.72 / 6.26 / 6.96 | 4.03 / 4.05 / 6.28 / 6.96 |

Regressions, with what was measured (final code, `out/ab/nomaskF`, `MASK_REFINE=0`):
- **man de_mean_r +0.33.** The refined mask drops the shirt and its wisps, which leaves 8 threads instead of 11.
  Without the refine, man scores de 3.81 with 7 trims and 11 colours. So the mask fix costs about 0.24 dE and saves
  2 trims and 3 colours.
- **sunflower de_mean_r 7.80 -> 8.98.**
  - The round-4 generator reproduces 7.78 exactly, so this is not noise.
  - The final code without the refine gives 8.50 (K=6, 11 trims). So about 0.7 dE comes from the routing and
    pull-compensation changes.
  - About 0.5 dE comes from the refine: the adaptive palette K drops from 6 to 4 on the slightly smaller mask.
- **macaw +1 trim, husky +1 trim:** these appear with `COMP_POLICY=1`. `COMP_POLICY=1` showed no gain in stack or
  share_1_5mm. `COMP_POLICY=0` was not re-run on the final code.
- **Runtime:** husky took 227 s in the gallery run with 4 parallel jobs. It was not timed serially. The uncached
  final re-route adds one routing pass when the cache was used.

## Stack and visible connectors: not met

stack_p99 is 6-7 on photos (target 5 = two full-density layers). The breakdown is strands 4, everything 6-7.

- Connective thread (connector + travel) is 4.7-11.6 m per photo, about a third of all thread. Its length is
  structural. Man has 1577 L0 streamlines of about 9 mm each, so the pieces number about 2600 and each needs a link.
- Measured on man / cat / macaw, none of these moved stack_p99 or connector mm:
  - no pull comp at abutting ends;
  - STICK 14 / 25: runs -25%, connector mm flat;
  - L1 off: strands 4 -> 3, but all stays 6, and dE +0.3-0.6;
  - DSEP 0.45;
  - chain flow weight 0.25 / 0;
  - a cross-thread connector-load cost in route_hidden;
  - a per-commit stack cap inside chain (`STACK_CAP` 2 or 3). That one also raised trims: man 4 -> 7-8, macaw 3 -> 4-5.
- Offline on the dumped segments (`DUMP=1`, `out/ab/load3/*_segs.pkl`), stack_p99 reaches 5 only if connectors never
  stack:
  - F + min(C, 1) gives 5 on man and cat;
  - zeroing C where strands > 2 gives 5 on both;
  - dropping links longer than 8 mm gives 5 on man but 6 on cat (115 such links hold 2.4 m on man).

  The online cap did not get there, because chain's fallbacks (plain ≤ 1 mm hops, last-resort routes) still accept
  thick pixels.
- Next step: fewer, longer L0 streamlines (a smoother L0 field or strand joining), so there are fewer links, rather
  than a routing penalty.
- Visible connective over 6 dE is now measured honestly: 160-1400 mm per photo, longest run 2.5-39 mm (cat 38.8).
  In the final gallery renders the pale web is still visible on cat, husky and sunflower.

## Still open (not attempted this round)

- **Feature details:**
  - the cat's pupil and catchlight, and white whisker coverage;
  - the girl's second eye and red lips: base `subject_mask` cuts them off along the profile. `mask_refine` only
    removes, never grows;
  - the macaw's beak hook: also outside the base mask;
  - butterfly antennae, rose petal folds, sunflower seed texture;
  - the satin blob in man's eye white still looks like a hexagon. A 95th-percentile colour plus its own thread
    (`far=8`) fixed the pink, but cost man 2 trims and macaw dE 0.24, so it was reverted.
- **Masks:**
  - the butterfly keeps its green leaf patch and the black wedge next to the body;
  - the sunflower's background leaves stay (they are sharp and colour-distinct from the backdrop, so they count as
    core);
  - the rose keeps its bottom leaf and pale rim;
  - straight crop edges where the subject touches the frame.
- **Flat path** (shapes 18 trims, stack 8): base path unchanged.
- **Man's face:** the shoulder wings and the drip are gone. The eye-white satin dots and the flat lip slab remain.
- **Cat:** it is now on light fabric, because its photo background is L* >= 50. The target portrait is on black. The
  white whiskers outside the silhouette still read on light fabric, but with less contrast.
- **Thread counts:** the colour cap of 12 binds on macaw and rose; there is no log of which colour was refused.
- **uncovered_travel:** 2.0-2.9% of travel, against the 2% limit.
