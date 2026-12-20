# Round 1 — generic pipeline (no animal detectors)

Everything is in `analysis.py`, `generate.py` and `stitchcore.py` (metrics speed-up only). `render3d.py` and `gallery.py` are unchanged.
`--hints` was removed; all images use the same code and parameters.

## What changed

**Subject mask** (`analysis.subject_mask`): replaces the animal mask (centre ellipse plus largest component).
- Background model: k-means (k=3) on a border ring in Lab. A cluster counts as background when it is smooth (L sd < 1 or Laplacian energy < p35).
- Flat art (median Laplacian focus < 1e-3) and scenes with < 10% background stitch the whole image.
- Photos are refined with GrabCut: sure background from the border model, sharp pixels sure foreground. Holes GrabCut cuts inside the subject are given back.
- Every component of at least 20 mm² is kept, and only holes under 3 mm² are filled.
- In flat art, palette entries within dE 12 of the background colour are dropped, so the white canvas is never stitched.
- In photos, mask pixels within 1.5 mm of the mask edge and within dE 12 of a background colour are dropped. This removed the stitched halo (rose trims 26→13, tabby 16→12).

**Direction field** (`direction_field`): structure tensor with a normalized-convolution fill (sigma 4 mm). The radial nose prior and the nose sign flip are gone.

**Palette**:
- K = the smallest K in 3..10 with mean dE76 ≤ 6, or the elbow, where one more colour improves error by less than 8%. Busy photos stop at K 5–7; more colours only meant more islands and more trims.
- Outlier clusters (pixels more than 14 dE from every centre) are added and near-duplicates (dE < 5) merged.
- Ridge lines get their own thread when no thread is within dE 10. Cap: 14 threads.

**Regions and technique by generic features** (`build_regions`):
- Colour components are classified by width (distance transform), area, elongation, ring contrast, solidity, isolation and flatness. Flatness is the RMS of a fine L high-pass over the eroded interior, threshold 1.0 for flat art and 0.5 for photos.
- line (≤ 1.2 mm wide, ≥ 3 mm long, contrast ≥ 15, flat surroundings): bean stitch in its own colour.
- blob (≤ 80 mm², ring dE ≥ 15, elongation ≤ 3, solidity ≥ 0.85, isolated, i.e. fewer than 2 other blobs of any colour within 6 mm): concentric (round) or satin.
- band (flat, 1.2–7 mm wide, elongated): satin column along the smoothed skeleton.
- flat fill: tatami. Rows 0.4 mm apart on a brick grid at the long axis of minAreaRect; the 0.4 mm row turn is merged into the midpoint of the two row ends.
- textured: strands (streamlines along the field). A gap-fill pass covers only real holes: coverage is drawn at 0.5 mm and holes are eroded.
- Islands merge into their neighbour: under 60 mm² in photos, under 8 mm² in flat art. High-contrast isolated details are exempt.

**Ridge lines** (`find_lines`): one detector for both polarities.
- Sato filter with sigmas in mm, then a two-sided profile test and regional contrast ≥ 5.
- Texture rejection only for lines under 8 mm.
- The line colour is the extreme pixel (darkest or brightest) within ±1 px per sample, median along the line, so whiskers stay white.
- This replaces the eye, nose and whisker detectors. The cat now gets white whiskers, eyes (concentric blobs) and an eyeline, all from generic rules.

**Layering**: a line colour with ≤ 25% of its length on bands or blobs is sewn first, in a corridor cut out of later fills, so its connectors hide under those fills. Otherwise it is sewn on top.

**Machine rules** (`emit`, `route`):
- 0.7 mm tie-in and tie-off locks around every trim and colour change.
- Hard 0.5 mm minimum applied to fill, travel and strand points.
- Every needle point is clipped to the design.
- Visible strand connector (≤ 8 mm, within 30° of the field, over bare fabric) as a last resort before a trim. It fired once in all runs, so it is effectively inert; delete it if round 2 does not need it.
- Trims counted by element (`routing.trim_before_<tag>`).

**Metrics**: new keys fabric_show, travel_share, thread_mm_by_tag, elements, mask, lines, stack_p99_breakdown and routing.trim_before_*. `stitchcore` rasterises each segment into a crop: same numbers, about 8× faster.

## Metrics, round 0 → round 1 (same gallery, 120 mm wide)

| image | colours 0→1 | stitches 0→1 | trims 0→1 | stack_p99 0→1 | conn_uncovered 0→1 | fabric_show | travel_share | too_short/long | elements |
|---|---|---|---|---|---|---|---|---|---|
| cat_vibrissae | 8→8 | 10927→19767 | 13→16 | 10→11 | 0.0→0.073 | 0.0922 | 0.405 | 0/0 | strands 18, concentric 3, bean 16 |
| husky | 7→8 | 7631→32924 | 11→11 | 8→10 | 0.13→0.112 | 0.092 | 0.406 | 0/0 | strands 31, satin 2 |
| man | 6→7 | 9239→15239 | 4→15 | 10→10 | 0.126→0.14 | 0.0724 | 0.369 | 0/0 | strands 12, satin_column 1, tatami 8, satin 4, concentric 2, bean 2 |
| girl | 7→8 | 6315→15791 | 3→3 | 9→9 | 0.06→0.081 | 0.0917 | 0.396 | 0/0 | strands 13, tatami 1, satin 2, bean 1 |
| macaw | 7→13 | 14431→22218 | 7→9 | 8→9 | 0.089→0.158 | 0.101 | 0.425 | 0/0 | strands 22, concentric 3, satin 6, bean 8 |
| rose | 6→7 | 8322→11576 | 0→13 | 10→8 | 0.196→0.16 | 0.0505 | 0.37 | 0/0 | strands 21, tatami 11, concentric 3, satin 8, bean 1 |
| butterfly | 6→10 | 4388→8552 | 6→12 | 10→11 | 0.0→0.054 | 0.0548 | 0.322 | 0/0 | strands 13, concentric 5, tatami 8, satin_column 1, satin 3, bean 5 |
| sunflower | 7→11 | 6064→33472 | 10→53 | 9→12 | 0.086→0.073 | 0.0726 | 0.392 | 0/0 | strands 68, satin 28, tatami 8, concentric 23, bean 3 |
| shapes | 5→8 | 5579→4581 | 3→23 | 8→6 | 0.406→0.11 | 0.0283 | 0.096 | 0/0 | satin_column 6, tatami 4, bean 15 |
| illustration | 6→9 | 3134→18868 | 5→3 | 9→6 | 0.392→0.194 | 0.0187 | 0.368 | 0/0 | tatami 7, satin_column 1, concentric 1, bean 35 |
| tabby | –→7 | –→25090 | –→12 | –→11 | –→0.074 | 0.0676 | 0.422 | 0/0 | strands 32, satin 9, concentric 2, tatami 1 |

How to read it:
- **Trims are a regression on a hard requirement**: 7 of 10 gallery images have more trims than round 0 (sunflower 10→53, shapes 3→23, man 4→15, rose 0→13). Round 0 had few trims mainly because it stitched one animal blob.
- One block per colour holds on all 11 runs (color_changes = colours − 1), and every pull_compensation value matches clamp(0.1+0.015·sqrt(area), 0.1, 0.6). Both were asserted by script.
- Round 0 stitched only the animal blob, so stitch counts are not comparable. Round 1 stitches the whole subject or scene: man, girl and husky are whole, and sunflower and rose are full scenes.
- All 11 runs: 0 too-short and 0 too-long stitches; median stitch 1.75–3.5 mm; 89–97% of stitches are 1–5 mm.
- Pull compensation is logged per element in `pull_compensation`.
- tabby: `generate.py samples/tabby.jpg --width-mm 120 --out out/tabby`. 7 colours, 12 trims, whole cat with eyes. Mask: background fraction 0.42, not flat art.

## Where I departed from the critics, and why

- Interleaved shades in one area were not done. One block per colour, with few trims, is a hard requirement, and interleaving doubles the runs per area.
- Gallery KEYS were not changed, because gallery.py may only get bug fixes. The new metrics are in each `*_metrics.json`.
- Detail threshold DETAIL_DE is 15. At 18 the cat loses its eyes and sunflower saves only 5 trims.
- Experiment, reverted: skipping corridors through bands and blobs did not keep the shapes rings whole (24 trims vs 23). The rings are cut earlier, when the pinstripe pixels are inpainted with background in build_regions.
- Strand spacing stays 0.5 mm. At 0.45, stack_p99 went from 10 to 12 with no change in fabric_show. The bare fabric is thin slivers where streamlines fan apart, not holes, so the hole fill did nothing and was removed.

## Still open

- **Trims on busy scenes**: sunflower 53, shapes 23, cat 16, man 15, rose 13.
  - Sunflower: 63 strand islands plus about 70 satin and concentric blobs in the leaves.
  - Shapes: line-pixel inpainting gives background to the pinstripe pixels that cross the purple rings, so the rings fall apart into arcs, one trim each. Fix: inpaint line pixels from non-background labels when the line crosses a component.
  - Next step: route each colour as one graph (MST over pieces, connectors along same-colour regions), not chunk by chunk.
- **stack_p99 is 9–12 on photos**: mostly where strands from neighbouring colours overlap at feathered edges, plus travel. Without travel and hops it is 5–7. SPEC asks for about 2 layers, so this needs a shared edge between colours instead of feather overlap.
- **fabric_show is 5–10% in strands**: fan-out slivers. They need splitting or streamline seeding at divergence points.
- **travel_share is about 0.4 on strand images**: much of the thread runs under later colours. It is hidden, but it is wasted thread and adds stacking.
- **Illustration**: one sky-colour travel diagonal runs on top of the sky fill (same-colour travel is allowed over its own colour's stitches).
- **Cat**: no pupil or catchlight inside the eye. The blob is single-colour concentric.
- **Dart port**: every step is OpenCV primitives (k-means, GrabCut, distance transform, Sato as Hessian eigenvalues, connected components, polylines) plus plain loops. GrabCut has no pure-Dart equivalent, so the port needs FFI to OpenCV or a simpler graph-cut. Everything else ports directly.
