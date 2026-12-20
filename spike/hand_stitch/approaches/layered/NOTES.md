# Layered thread painting: stitch-level dithering on one shared strand lattice

`python approaches/layered/gen.py samples/X.jpg --width-mm 120 --out <prefix>` (same CLI and outputs as
base/generate.py, plus `_debug.png` and `_compare.png`). Score:
`.venv/bin/python eval_fidelity.py --gen approaches/layered/gen.py --images cat_vibrissae,man,macaw,shapes --out approaches/layered/out`.
Runtime is 17-53 s per photo.

## Approach

This ended up as a **single-layer partition**, not stacked layers: every point of the subject gets one stitch of one
thread, and the shades blend because neighbouring stitches dither.

1. **Flat art goes to the base pipeline.** When `analysis.subject_mask` says `synthetic`, `base/generate.main()` runs
   unchanged, so shapes and illustration score exactly like the control.
2. **Lattice.** `base.streamlines` (Jobard-Lefer, 0.4 mm apart, with gap fill) covers the whole subject mask.
   - The field is the fine structure-tensor field where the fine-scale coherence is high (fur, hair, feathers), and a
     6 mm-smoothed field where it is low (skin, petals).
   - Each streamline is cut into stitches of random length 1.8-3.6 mm with a random phase, so neighbouring strands
     stagger like long-and-short stitch.
   - A stitch also ends early (at least 1 mm long) where the photo colour along the strand moves more than 8 dE from
     the stitch mean so far. Stitch ends therefore land on edges such as eyelids and lip lines.
3. **Palette.** `analysis.palette` (adaptive K plus detail colours), then at most 2 extra threads, added only for photo
   colours that no blend of two palette threads reaches: more than 15 dE away, over at least 20 mm².
4. **Colour per stitch by error diffusion in Lab.**
   - The target is the photo blurred 0.3 mm, averaged at 3 points along the stitch.
   - Stitches are processed strand by strand. Each takes the candidate thread nearest to its target plus the
     accumulated error. Candidates are the threads within 14 dE of its best thread: shades of one base colour, as in
     Embird's Sfumato.
   - The residual is spread over the unassigned stitches within 2 mm (Gaussian, sigma 0.8 mm). A 7 dE bonus for
     keeping the previous stitch's thread lengthens runs.
   - Result: the 1 mm average matches the photo, and shade borders feather stitch by stitch, without patches.
5. **Runs and trees.**
   - Consecutive same-thread stitches on a strand form a run.
   - Runs of one thread are joined into strand trees by short hops (`base.strand_forest`) and sewn by `euler_tour`.
   - A tree holding less than 80 mm of thread gives its runs to a thread that already has a stitch within 2 mm,
     preferring candidate shades. This repeats until nothing moves.
6. **Sewing order and connectors.**
   - Threads with the most trees are sewn first, so their connectors between trees hide under every later thread.
     Ties go to the thread with the highest hop ratio.
   - A thread that carries ridge lines is sewn last.
   - A connector between trees takes the least-visible path. Visibility per pixel is 0 under later stitches and
     otherwise dE to the top thread / 25 (1 on fabric). The path comes from `route_through_array`, first in a local
     window, then over the whole design.
   - A connector is accepted if it shows at most 4 "contrast-mm"; otherwise it becomes a jump plus trim.
7. **Lines.** Ridge lines (`analysis.find_lines`: whiskers, lashes) are bean-stitched root > tip > root on top. A thread
   is chosen by polarity per line group.
8. **Pull compensation.** `comp_mm = clamp(0.1 + 0.015 * sqrt(area), 0.1, 0.6)`, applied by moving the end needle
   points outward.
   - A strand end on the subject outline uses the area of its mask component (0.6 mm on these images).
   - An interior run end uses the run's own area (0.4 mm x length, about 0.13-0.2 mm of overlap into the next shade).
   - Both values are logged per thread in `_metrics.json` under `pull_compensation`.

## Final numbers (120 mm wide, `approaches/layered/out/`)

| image | de_mean | detail_corr | colors | trims | stitches | share_1_5mm | too_short | too_long | stack_p99 | uncovered_travel_mm |
|---|---|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | 4.97 (control 8.68) | 0.693 (0.407) | 7 | 8 (16) | 20646 | 0.980 | 0 | 0 | 10 (11) | 134.3 (89.7) |
| man | 4.95 (8.96) | 0.893 (0.757) | 7 | 1 (6) | 13015 | 0.985 | 0 | 0 | 8 (10) | 84.7 (58.5) |
| macaw | 7.22 (11.70) | 0.769 (0.407) | 10 | 5 (8) | 26395 | 0.982 | 0 | 0 | 9 (9) | 193.7 (119.2) |
| shapes | 6.96 (6.96) | 0.885 (0.885) | 8 | 18 (18) | 5672 | 0.942 | 0 | 0 | 8 (8) | 4.1 (4.1) |

**Extra gallery photos, final code.** There is no control fidelity for these; trims are compared with round 3
(`base/NOTES_round3.md`).

| image | de_mean | detail_corr | colors | trims (round-3 trims) | stack_p99 | uncovered_travel_mm |
|---|---|---|---|---|---|---|
| girl | 4.91 | 0.827 | 8 | 2 (5) | 8 | 90.5 |
| husky | 5.34 | 0.884 | 9 | 13 (9) | 9 | 249.8 |
| rose | 7.06 | 0.792 | 11 | 7 (12) | 8 | 115.8 |
| sunflower | 9.09 | 0.824 | 9 | 12 (13) | 9 | 130.6 |

Pull compensation is really sewn: on man, needle points outside the subject mask lie a median 0.27 mm out
(p90 0.62 mm).

**Breakdown on man** (the other photos look the same):
- stack_p99 is 3 for the strands alone, 6 with hops, and 8 with travel.
- Thread length: fur 13256 mm, hops 6706 mm, travel 4941 mm.
- Connectors between trees are cheap: 386 mm in total, 5 mm of it uncovered.
- Uncovered travel most likely comes from the euler-tour underpaths, where `emit` drops needle points under 1 mm
  (not tested). The share is 1.6-1.8% of all travel.

`render3d.py` output is in `out/man_real.png` and `out/cat_vibrissae_real.png`. Both read as thread painting: strands
follow the fur and skin flow, and shades interleave stitch by stitch.

## What worked

- **Stitch-level dithering on one lattice.** This removed the posterisation. Fidelity is far better than the control on
  every photo: dE drops 35-45%, and detail_corr rises from 0.41 to 0.69-0.77 on cat and macaw.
  - The ideal bound with this palette, scored with the eval's own `score()` on the photo itself, is dE 3.9 for
    nearest-thread assignment and 2.5 for a two-thread blend (man). The palette was not the limiter on man or cat.
  - The control lost most of its fidelity to region merging and coverage, not to the colours.
- **Tree tours plus ordering by tree count.** On man, the greedy chain with hidden-travel routing gave 147 trims, then
  39 after allowing small visible bits. The `base.strand_forest`/`euler_tour` trees, with the threads that have the
  most trees sewn first, brought it to 7.
- **Neighbour-aware small-tree merging,** looped until stable, is the knob between trims and fidelity.

  | KEEP_MM | man trims | man dE |
  |---|---|---|
  | 30 | 5 | 4.71 |
  | 80 | 1 | 4.99 |
  | 200 | 4 | 5.54 |
  | 1000 | 0 | 8.34 (fidelity collapses) |

  80 was chosen.
- **Contrast-weighted connector visibility** (dE to the top thread), with slits between strands filled before
  measuring. A connector over a similar shade does not count as visible.
- **Stitches ending at colour edges:** cat dE 5.41 to 4.78.
- **Unmixable-colour threads:** macaw dE 7.6 to 7.2, detail_corr 0.78 to 0.81 with 2 extra threads.
  - Bug found on the way: picking the largest cluster over all k always picked k=1, the mean of all far pixels. That
    added one grey-purple thread three times.

## What failed or was dropped

- **Island proxy for routing.** Components of (own | sewn later) dilated 0.5-1.5 mm, used to order threads and to
  reassign stray islands, never matched the real router: the proxy said 1 island per thread while the router made
  34-39 trims.
  - The Euclidean greedy chain inside an island asks for connectors that are only connected along long winding
    paths. This was replaced by tree tours.
- **Pinning an area thread to the end of the order for one short ridge line:** +15 trims on man. Lines of an area
  thread now need at least 30 mm, or they are dropped (the lattice already dithers them).
- **Dark-to-light order with tree tours:** man 16 trims, against 7-10 when ordered by tree count.
- **No-op knobs, removed:**
  - island-count local search on the order;
  - field-aligned visible "strand" connectors up to 10-15 mm (never triggered, because the remaining trims are 20-90 mm
    jumps).
- **Hurt more than they helped:**
  - higher stickiness (`STICK` 12-35): detail_corr 0.92 to 0.83, hops barely fell;
  - no gap fill: cat dE 5.4 to 8.1;
  - the DFS tour instead of the Euler tour: travel doubled.

## Open problems

- **stack_p99 is 8-10, not 3.** That is no worse than the control (8-11), but the target is missed.
  - The strand layer alone is 3. Hops add 3 and euler-tour travel adds 2.
  - Hops are half as long as the visible strands in total, because the lattice has about 1600 short streamlines (median
    4 mm, half of them from gap fill) and every run needs a hop.
  - On skin, hops of a contrasting shade (salmon on brown) show as small zigzags on top.
  - Fix ideas: longer streamlines (a smoother field, gap-fill lines merged into neighbours), colour-aware hop cost in
    `strand_forest`, or sewing a sparse shade before the dense ones.
- **uncovered_travel_mm is above the control on all three photos** (84-194 mm). It is 1.6-1.8% of travel.
- **Trims off the scored set are mixed.** On the final code, man is 1, cat 8 and macaw 5, against 6, 16 and 8 for the
  control. Husky is 13 against 9 in round 3, sunflower 12 against 13.
  - Man's single trim is inside the run-to-run noise: KEEP_MM 30, 80 and 200 gave 5, 1 and 4 trims.
  - The whisker thread on cat accounts for most of the cat trims: bean lines are sewn last and the roots are 9-80 mm
    apart.
- **Details lost:**
  - The slit pupils and catchlights are lost: there is no blob path, and the lattice runs across the slit.
  - The cat's pink nose renders grey, because no thread is that pink.
  - Bean whiskers sometimes zigzag where `find_lines` traced a jagged ridge.
- **Hand-tuned constants:** KEEP_MM, VIS_CAP and CUT_DE. Trims move by about +-3 between runs when any of them
  changes, so differences of one or two trims are noise.

## Dart port

Everything except `route_through_array` is plain array code:
- streamlines;
- the error-diffusion loop over a k-d tree neighbour list (a grid hash is enough);
- connected components;
- small k-means.

`route_through_array` is a Dijkstra on a cost grid, and the base already isolates it. The base pieces reused here
(`subject_mask` with GrabCut, `find_lines` with Sato and skeletonize, `strand_forest`/`euler_tour` with networkx) keep
the port notes of `base/NOTES_round*.md`.
