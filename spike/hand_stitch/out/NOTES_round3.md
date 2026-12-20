# Round 3: notes

Same code and parameters for every image, no hints. `.venv/bin/python gallery.py` regenerates the 10 gallery images;
tabby: `generate.py samples/tabby.jpg --width-mm 120 --out out/tabby`. Round-3 start code and metrics (re-measured with
the new metrics below) are in `out/baseline_r3/`. `python3 stitchcore.py` passes; too_short and too_long are 0 on all 11.

## New metrics (generate.py `extra_metrics`, in every `*_metrics.json`)
- `fabric_show_strict`: fabric inside the eroded mask, drawing only real stitches (no hop/connector/travel/lock).
- `visible_connective_mm`, `connective_mm`, `max_visible_run_mm`: hop/connector/travel length not covered by any later
  stitch, and its longest contiguous run.
- `hop_offflow_share`: hop mm more than 45 deg off the direction field / fur mm.
- `stack_p90`, `hotspot_px` (pixels with stack >= 12).

## Metrics, round-3 start > now

| image | colours | trims | max runs/colour | stack p99 | stack p90 | fabric_show_strict | off-flow hop share | visible connective mm | longest visible run mm | travel share | uncovered travel % | stitches <1 mm |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | 7 > 8 | 10 > 16 | 7 > 11 | 10 > 11 | 6 > 7 | 0.0374 > 0.0288 | 0.1131 > 0.0223 | 1701.3 > 2423.5 | 25.7 > 12.8 | 0.197 > 0.168 | 1.2 > 1.2 | 451 > 418 |
| husky | 8 > 8 | 12 > 9 | 5 > 4 | 10 > 10 | 6 > 6 | 0.029 > 0.0341 | 0.1075 > 0.0157 | 2990.2 > 3652.6 | 7.5 > 10.9 | 0.228 > 0.183 | 0.8 > 1.4 | 698 > 498 |
| man | 7 > 7 | 8 > 6 | 6 > 7 | 10 > 10 | 6 > 6 | 0.0336 > 0.0326 | 0.1065 > 0.024 | 1544.1 > 1634.9 | 12.8 > 7.4 | 0.18 > 0.161 | 1.3 > 1.2 | 320 > 235 |
| girl | 8 > 9 | 5 > 5 | 4 > 3 | 9 > 10 | 6 > 6 | 0.0263 > 0.0286 | 0.0956 > 0.0243 | 1365.4 > 1934.5 | 5.2 > 7.8 | 0.216 > 0.177 | 0.5 > 0.9 | 288 > 257 |
| macaw | 13 > 6 | 2 > 8 | 2 > 5 | 9 > 9 | 5 > 5 | 0.0346 > 0.034 | 0.1052 > 0.0153 | 2135.8 > 3011.4 | 10.9 > 15.8 | 0.199 > 0.144 | 1.0 > 1.7 | 427 > 412 |
| rose | 5 > 7 | 6 > 12 | 3 > 8 | 10 > 9 | 6 > 6 | 0.0297 > 0.0343 | 0.098 > 0.0252 | 1099.7 > 1850.6 | 7.5 > 8.6 | 0.201 > 0.147 | 0.7 > 1.0 | 284 > 309 |
| butterfly | 7 > 7 | 3 > 8 | 3 > 6 | 9 > 10 | 5 > 6 | 0.0734 > 0.0757 | 0.1287 > 0.0389 | 522.3 > 652.7 | 7.5 > 7.1 | 0.166 > 0.147 | 1.8 > 2.3 | 141 > 141 |
| sunflower | 7 > 7 | 5 > 13 | 4 > 5 | 8 > 9 | 5 > 6 | 0.0403 > 0.054 | 0.1099 > 0.0248 | 1308.0 > 1815.9 | 8.3 > 7.5 | 0.179 > 0.149 | 1.6 > 1.8 | 248 > 288 |
| shapes | 8 > 8 | 18 > 18 | 12 > 13 | 8 > 8 | 4 > 4 | 0.0011 > 0.0009 | 0.0 > 0.0 | 3.4 > 10.8 | 1.7 > 2.1 | 0.002 > 0.003 | 1.1 > 8.5 | 236 > 250 |
| illustration | 10 > 10 | 11 > 10 | 6 > 7 | 5 > 5 | 2 > 2 | 0.0049 > 0.0051 | 0.0 > 0.0 | 69.4 > 75.8 | 24.0 > 25.5 | 0.014 > 0.016 | 1.6 > 4.3 | 1023 > 1032 |
| tabby | 7 > 7 | 11 > 11 | 6 > 5 | 10 > 10 | 6 > 6 | 0.0688 > 0.0569 | 0.1219 > 0.0228 | 2025.0 > 2729.8 | 12.3 > 10.2 | 0.199 > 0.156 | 1.3 > 1.5 | 467 > 403 |

**Trims are a regression on hard requirement 2.** The 8 gallery photos went from 51 to 77 trims.
- The trim gate (<= 1.5 x colours) passes on 7 of 11: husky, man, girl, macaw, butterfly, illustration and tabby.
- It fails on 4:
  - cat, 16 for 8: 10 are whisker groups now sewn on top in one white thread;
  - rose, 12 for 7;
  - sunflower, 13 for 7;
  - shapes, 18 for 8, unchanged (11 are disjoint lines on bare fabric).
- Where the photo trims come from, per `routing.trim_before_*`:
  - lines sewn on top (no corridor);
  - one nested satin per blob (pupils, eye-spot centres);
  - the stricter same-colour soft-travel rule, about +9 on 8 photos;
  - BLOB_DE 18 > 15, which brings back the husky irises: +3.

**Uncovered travel.** It is over the 2% SPEC gate on shapes (8.5%, of only about 50 mm of travel), illustration
(4.3%) and butterfly (2.3%).

**Hops.** Hops now run with the flow, but there are more of them: visible connective mm rose 30-75% on photos.

too_short and too_long are 0 on all 11, and `python3 stitchcore.py` passes.

## What changed

1. **Subject mask** (`analysis.subject_mask`)
   - A defocused flood component that matches the sharp subject's colours is still foreground, except its large
     (>= 3% of the image) border-touching part that is tonally flat over 3 mm (L std < 2.2) and blurrier than 0.8x the
     subject. That is the husky's grey wall (std ~1.5) versus its blurred muzzle (std 3-10).
   - The kept foreground blur is GC_PR_FGD in GrabCut, so GrabCut no longer re-cuts it.
   - The whole-image threshold is now 6% background, down from 10%, because the husky wall is 7.8%.
   - The mask is upscaled smoothly (sigma 1 px blur at 480 px, linear resize, threshold 0.5) instead of with
     nearest-neighbour, so outlines are no longer stair-stepped.
   - Result: the husky wall is gone and the muzzle is kept, the rose stem is kept, and the macaw's lower beak is back.
     Checked on all 22 samples with an overlay montage.
   - Side effects on the extra samples:
     - whitecat and strawberry are no longer whole-image and lose some subject;
     - greenmacaw and woman take in more background;
     - the cat_vibrissae blurred-body region grew.
2. **Cross-flow hops** (`strand_forest`, `euler_tour`)
   - Hop cost is d * (1 + 6 sin^2 phi), where phi is the angle to the field at the hop midpoint.
   - Pairing hops more than 40 deg off the flow and at least 1 mm long are skipped.
   - off-flow hop share fell from 10-13% to 1.5-3.8% (gate: < 3%; butterfly 3.8% and rose 3.0% are just over).
   - Tried and reverted: folding a hop into the neighbouring fur stitch. It reached 1%, but uncovered travel rose 4x
     and fabric_show went from 0.03 to 0.05.
3. **Direction field in mm.** The tensor sigma is max(6 px, 1.2 mm) and the final blur max(5 px, 1.0 mm). Smooth zones
   (skin, petals) follow a field smoothed over 6 mm (was 3). Strands now run in parallel flows (cat forehead, husky,
   man's skin).
4. **Lines**
   - Photos: every line is sewn on top (no corridor).
   - Flat art: a line colour keeps the round-2 corridor only when its pieces are scattered (more than 2 gaps over 3 mm
     in a nearest-neighbour chain: rays, grass ticks). Otherwise it is sewn on top (tree ring, window, house outline).
     Rows no longer enter a corridor (pull compensation 0 there).
   - Ridge-line threads are chosen by polarity: p90 (bright) or p10 (dark) of the extreme pixels. Among existing threads,
     a candidate must be >= 15 L brighter (or darker) than the flanks, nearest in a*b*, within dE 10. Otherwise the line
     goes to a new line thread, created only if its lines total >= 30 mm.
   - When a line thread exists for a polarity, all ridge lines of that polarity use it. The cat's whiskers are now all
     white, one block, sewn last; before, they were spread over 3 grey area threads.
   - Photos: a new line thread carrying < 30 mm of line is merged into the nearest thread, and unused threads are
     removed. The macaw went from 13 to 8 colours.
   - `find_lines` rejects seams: a ridge whose two flanks differ in a*b* by more than 10.
   - Ridge lines are sewn as bean root > tip > back to the root (4 passes). The root is the end deeper inside the mask.
5. **Details**
   - `analysis.palette` gains `_detail_colours`, for photos only: components of pixels > 12 dE from every centre,
     0.5-60 mm2, with ring contrast >= 25, add their colour (most salient first, at most 4).
     - A colour is added only when it is > 24 dE from every centre (a new hue). Extra shades left large unstitched
       mask areas on the sunflower (fabric 0.05 > 0.10; confirmed by rerunning without them).
     - The girl's bindi now shows.
   - BLOB_DE is 18 > 15: the husky's blue irises (ring dE 16) had melted into dark discs after the mask change.
   - Blobs: a blob nested in another blob's box (pupil in iris, eye-spot rings) is exempt from the same-colour isolation
     demotion and counts half against BLOB_MAX.
   - Inside each blob's convex hull, pixels outside the blob are quantised on the unblurred image. The most salient part
     (dE >= 30, >= 0.5 mm2) becomes a satin in its own colour, and strands avoid it. The cat's slit pupil is now a dark
     satin in the iris. At most one part per blob: allowing all parts gave sunflower 32 trims and butterfly 17.
   - Small blobs (< 4 mm2) take their thread by polarity (p90 L for bright, p10 for dark), so catchlights use the light
     thread. Applying this to every blob turned the husky's blue irises dark, so it is limited to small blobs.
6. **Shade blending**: feather 2 > 3 mm and SHADE_DE 25 > 35. Spill strands still reach 3 mm.
7. **Tatami**
   - A row's pull compensation is capped at 0.25 x its raw length, and rows under 0.5 mm are skipped, so apexes are not
     blunted by a 1.3 mm flat top.
   - No row stitch is longer than L + 0.5. Long gaps at row ends are split evenly.
8. **Connectors**
   - Same-colour soft travel may show at most 4 mm (SOFT_MAX). It may show up to 15 mm only when its visible parts run
     within 20 deg of the strand field.
   - Soft travel and the first stitch of an 'along' connector are now tagged `connector` (visible), not travel or the
     element's tag.
   - longest visible run: cat 25.7 > 12.8 mm.

## Where I departed from the critics, and why
- **Posterisation (blocker).** The shade-family layered rewrite (darkest base everywhere, lighter layers by weight) was
  not done.
  - It adds a full layer while stack_p99 is already about 10.
  - Each piece of the cheaper version cost trims:
    - TEX_ISLAND 25 and CLOSE_MM 2.5: 57 > 97 trims on 8 photos (reverted).
    - A 5 mm spill: +10 trims (reverted).
  - Only the wider feather was kept. Photos still read as hard shade patches. This is the main open item.
- **Smooth > tatami.** Not done. Smooth zones use the 6 mm field instead, which reads more like a guided fill than combed
  hair.
- **Visible connector <= 1.5 mm (max_visible_run <= 2 mm).**
  - Trims on 8 photos: 67 with the old budget, 107 with a 1.5 mm cap, 94 with a 4 mm cap, and 76 with 4 mm plus the
    field-aligned exception.
  - Kept: 4 mm, or up to 15 mm when aligned with the field.
  - So max_visible_run is 8-12 mm on photos, not 2 mm. Fewer trims is the user's hard requirement.
- **Lines on top in flat art.** With all lines on top, illustration had 36 trims (one per ray and grass tick).
  Scattered line colours keep the corridor.
- **gallery.pick_fabric**: left alone. It is a presentation choice, not a stitch-file bug.

## Still open
- Posterised shading on every photo: hard shade patches on sunflower petals, rose, husky and the man's face. It needs a
  layered shade-family fill whose lighter layers stay one connected region, so islands do not multiply trims.
- **Cat trims, 15 for 7 colours.** 10 of them come from whisker groups on top in one thread (the roots are 3-8 mm
  apart). The only cheaper option is a visible white connector or sewing the whiskers under the light fur.
- **stack_p99 9-11** against about 5. Hops still add about 2, travel about 3. The stack cap was not made global.
- **Eyes.**
  - Husky irises render as dark discs (the blue iris colour is not in the palette at K=9).
  - The cat iris concentric still leaves fabric gaps.
  - Some regions never reach the zone loop and stay unstitched. The cause is unknown; seen on the sunflower with
    extra shade colours.
  - The man has no eye whites.
  - The girl's lips are still skin-coloured strands.
- **Subject mask leftovers.** The butterfly bokeh (green and black chunks), the sunflower foliage choice and the
  macaw's lower beak were not addressed.
- **Not done:** the shapes radial gradient (still 3 satin rings), the illustration outline merged into the door
  colour, bean corner pinning (window octagon), and TAG_MIN 1.5 for travel and hops (under_1mm is still 240-520 per
  photo).
- **Not checked:** the extra samples' stitch output (`--all`; only their masks were checked), and real machine sew-out.

## Dart port notes
Nothing new beyond round 2. The wall test is box filters (mean, std). The hop weighting is a sin^2 of the angle
difference. The detail colours are connected components plus ring means. All are plain array code.
