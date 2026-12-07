# research:thread-painting

Each number below is tagged by how it was checked. [R] means I read it on a fetched page or in source code. [S] means it came from a search-result snippet only and the page was not read. [I] means it is my own inference.

MACHINE LIMITS
- Minimum stitch lengths [R, Melco]: walk/run 1.5 mm, satin 1.0 mm, fill 2.0 mm. Melco also says to avoid any stitch under 1 mm, because most needles are 0.7-0.8 mm in diameter (1 point = 0.1 mm).
- Maximum stitch length [R, Wilcom]: 12.1 mm for ternary formats (Tajima/DST) and 12.7 mm for binary formats (Barudan). This is the format's limit on stitch length. It is not the auto-jump default. Wilcom documents a "Max jump / Auto Jump" field but gives no default value, and I found none.
- Thread width and density [R, mrxstitch]: standard 40wt is about 0.4 mm wide. Rows 0.4 mm apart just touch, so 0.4 mm is the densest single-layer spacing to use where possible.
- 40wt specs [R, Wilcom thread blog]: about 120 denier x 2 ply, roughly 27 tex, paired with a 75/11 needle (0.75 mm).
- Ink/Stitch defaults [R, source code]:
  - fill: row_spacing 0.25 mm, max_stitch_length 4.0 mm, 4 staggers, underlay row spacing 3x the fill spacing, underlay angle = fill angle + 90 degrees
  - running_stitch_length 2.5 mm; satin zigzag_spacing 0.4 mm
  - bean_stitch_repeats: 1 gives a triple pass, 2 gives five passes
  - min_stitch_len 0.1 mm (a software filter, not a machine floor)
  - collapse_len 3 mm: a gap longer than this between objects only adds tie-off and tie-in lock stitches. It does not trim.
- Brother home machines [S]: the jump-trim threshold can be set from 5 to 50 mm in 5 mm steps.
- Commercial Brother reading DST [S]: N consecutive jump codes are converted into a trim.

FUR
- Impressions magazine [R]:
  - Tatami default: 4 mm length, offset 0.25/0.25.
  - Short fur: 4 mm, offset A 0.5 / B 0, random 50.
  - Long fur: length varies 4-6 mm, offset A 1.0 / B 0. Use 70-90% random for sharper texture.
  - No edge-run underlay on fur, and leave the edges jagged.
  - Stitch the darkest shades first, then progressively lighter ones.
  - Three fur colours (main, shadow, highlight); keep black and white for eyes and nose.
  - Keep jumps running the same direction as the fill to remove trims.
  - Nose: vertical satin.
- Hatch [R]:
  - Satin fur: no underlay except one light global tatami at 0.80 mm spacing. Long narrow satin objects with both edges feathered, dark to light.
  - Fill fur: open tatami layers with density built up gradually, no underlay.
  - Control start and end points so travel lines stay hidden.
  - Use 3-5 shades of one colour family. Eyes, nose and mouth are digitized as the last objects.
- Sassy [R]:
  - Spacing: 0.40 mm for short coats, 0.45-0.50 mm for double coats, 0.45 mm or more for long-fur cats.
  - A realistic portrait uses 6-14 colours, and a 3-inch portrait needs about 40-80 objects.
- Infinity [R]: go dark to light with irregular overlapping edges, and lower the density where layers overlap. Fur grows outward from the nose, around the eyes and down the neck. Eyes, the nose highlight and whiskers go on top, last. Realistic style needs at least 4 inches.
- edutechwiki [R]: no more than 2 full-density layers stacked.
- mrxstitch [R]: build gradients from sparse passes, e.g. 1.2 mm spacing offset by 0.4 mm, so the layers interleave and add up to about 0.4 mm overall.
- PE-Design article [R]:
  - Base fill standard; second fill lighter (about 3.5 lines/mm).
  - Long hair: feather depth 4 mm or more, shingles overlapping 20-30%, stacked from the bottom up.
  - Join clumps with running-stitch connectors.
  - It describes the standard base density as "4.5 lines/mm or 0.45 mm". These contradict each other, since 4.5 lines/mm is 0.22 mm spacing.
- Snippets only [S]: fur satin 3.0 mm length at 0.3 mm density; "40wt rarely denser than 0.40 mm"; Wilcom tatami spacing 0.38 mm.

EYES
- Embroiderylegacy pet guide [R]: a crescent of colour, then a saturated pupil that overlaps it, then a minimal satin glint on top.
- Embroiderylegacy human-face guide [R]: opening, tear duct, iris, pupil, highlight, lid lines. Satin is for the lid.
- Sassy [R]: a small light catchlight placed at the correct angle.
- Embroiderylegacy anime guide [S]: a pupil narrower than one satin column cannot be rendered.
- I found no source for a radial-fill iris.

WHISKERS
- PE-Design [R]: freehand running-stitch lines.
- Bernina [S]: triple run, 4.0 mm for a hand-stitched look, 1.8 mm on curves.
- I found no published rule for tip handling or for travelling back.

CONFLICTS RESOLVED
- Layer order: dark to light, because four sources I read agree and only one snippet said otherwise.
- Eye timing: eyes last, as Hatch and Infinity say. "Begin with the eyes" was advice about where to start drawing, not sew order.

PROJECT CHECK
- The sample in `docs/emb_svg_format.md` puts `trim_after="true"` on every element. That goes against the user's fewer-trims requirement.
- Its `row_spacing_mm=0.25` is denser than 0.4 mm, so fur layers stacked at that spacing will build up stiff, over-dense patches.

## Rules
- Clamp every stitch: run/travel >= 1.5 mm, satin column width >= 1.0 mm, fill stitch >= 2.0 mm (Melco). Never emit < 1.0 mm except tie stitches. Max stitch <= 12.1 mm (DST/Tajima); split anything longer.
- Fur strand (fill-style tatami) length: short fur 4 mm; long fur random 4-6 mm; randomize offsets/phase 50-90% so penetrations don't align (Impressions).
- Strand angle follows a growth-direction field: outward from nose, around eyes, down neck (Infinity). Jitter the angle per strand +/-5-15 deg [I: no sourced number].
- Layer order is dark base, then mid, then light highlights (Impressions/Hatch/Sassy/Infinity). Use 3-5 shades per fur hue and 6-14 colours total for a realistic portrait.
- Density budget: one layer at 0.40 mm spacing is full coverage for 40wt (mrxstitch). The base fur layer is sparse: 0.45-0.50 mm for fluffy coats (Sassy), or a light 0.8 mm tatami base (Hatch). Each upper layer is sparser still, e.g. 1.2 mm spacing offset so rows interleave. The summed coverage at any point is at most about 2 full-density layers (edutechwiki). Enforce this with a per-cell penetration/coverage grid.
- Underlay: none, or one light tatami at about 0.8 mm under the whole fur area (Hatch). No underlay on fur detail and spot layers, no edge-run underlay, and leave fur edges jagged or feathered (Impressions).
- Trims (user requirement, first-class cost): route each colour as one continuous path. Travel with running stitches of at most about 2.5 mm, laid along the fill/strand direction and inside areas that later layers will cover (Impressions jumps-with-fill; Ink/Stitch underpath; PE-Design running connectors). Emit trim only when the travel would stay visible. Do not put trim_after on every element.
- Never chain separate strands with jumps. Make the walk between strand ends a hidden run under the next or a darker layer [I]. Note that Ink/Stitch collapse_len = 3 mm only adds tie stitches for gaps over 3 mm; it does not trim.
- Eyes go last, above all fur. Order: eye/iris colour block (satin if 1-7 mm wide, fill if wider), then saturated black pupil overlapping it, then rim (dark satin or run), then catchlight. Make the catchlight a tiny white satin bar >= 1.0 mm wide or a few stacked short stitches >= 1 mm, placed off-centre toward the light source (embroiderylegacy, Sassy).
- Nose: vertical satin (Impressions), or a small fill when wider than about 7 mm [I]. Add a single light region along the top edge for wet shine (Sassy). Make nostrils solid dark.
- Whiskers go last over everything (Infinity). Use a triple/bean run (Ink/Stitch bean_stitch_repeats=1) with 2.5-4 mm stitches, shortened toward about 1.8 mm on curves (Bernina, snippet only).
- To avoid a trim per whisker [I], stitch root to tip and back as an even number of passes (single out, single back, or bean out and back). The tip then stays free and the needle returns to the muzzle base, where the next whisker starts, hidden under the dark muzzle. Trim only between whisker clusters on opposite sides of the face.
- Skip details that cannot render: a pupil or highlight narrower than about 1 mm (one satin column) is dropped or merged. Keep a realistic portrait at least 4 inches (about 100 mm) wide (Infinity).

## Risks
- Some numbers come from search-result snippets only, and I never read the pages: Wilcom tatami 0.38 mm spacing, fur satin 3.0 mm length at 0.3 mm density, Bernina triple run 4.0 mm and 1.8 mm on curves, Brother jump-trim threshold 5-50 mm, and '40wt rarely denser than 0.40 mm'.
- No source gives Wilcom's default small-stitch or auto-jump values. The 0.5 mm and 7 mm figures came from my own search query and are unconfirmed, so do not use them.
- Not found in any source: a radial-fill iris, whisker length, handling of free whisker tips, and travelling back along a whisker. The whisker out-and-back routing and the +/-5-15 deg angle jitter in the rules are my own inference.
- Most fur and eye sources are vendor blogs, not tested specifications. The PE-Design density figure contradicts itself (4.5 lines/mm is 0.22 mm, not 0.45 mm).
- In the project, docs/emb_svg_format.md puts trim_after="true" on every element and uses row_spacing_mm=0.25, which is denser than the 0.4 mm single-layer ceiling. Stacking fur layers at that spacing will build up stiff, over-dense patches ("bulletproof") and add trims. The spike should override both.
- Industrial machines that read DST trim on a count of consecutive jump codes, not a distance. Long hidden travels must be real stitches no longer than 12.1 mm, not chained jumps, or the machine may cut the thread unexpectedly.
- None of the limits has been tested on a real machine sew-out, and the right values depend on fabric and stabilizer.

## Sources
- https://impressionsmagazine.com/process-technique/digitizing-realistic-designs-part-3-animals/16283/
- https://embroideryhoopstore.com/blogs/articles/digitizing-realistic-animal-fur-in-pe-design-manual-punch-custom-motifs-and-feathering-that-actually-sew-out
- https://hatchembroidery.com/resources/blog/digitizing-animals-with-hatch-creative-ways
- https://hatchembroidery.com/resources/blog/digitizing-animals-with-hatch-embroidery-free-king-parrot-design
- https://docs.wilcom.com/embroiderystudio/28/en/OnlineHelp/Setup/machines/machines-3.htm
- https://docs.wilcom.com/embroiderystudio/28/en/OnlineHelp/Quality/quality/quality-7.htm
- https://wilcom.com/resources/blog/thread-thickness-and-needle-size
- https://wilcom.com/resources/blog/run-stitch-outlines
- https://wilcom.com/resources/blog/tatami-stitch-what-is-it-and-some-basic-features
- https://melco-service.com/source1/Stitches_Too_Small.htm
- https://www.mrxstitch.com/density/
- https://edutechwiki.unige.ch/en/Stitch_Era_-_digitizing_complex_bitmap_images
- https://sassydigitizing.com/blog/digitizing/custom-pet-embroidery-digitizing
- https://www.infinitydigitizing.com/blog/pet-portrait-embroidery-digitizing
- https://embroiderylegacy.com/embroidery-digitizing-pet-portrait/
- https://embroiderylegacy.com/?p=284375
- https://github.com/inkstitch/inkstitch/blob/main/lib/elements/fill_stitch.py
- https://github.com/inkstitch/inkstitch/blob/main/lib/elements/stroke.py
- https://github.com/inkstitch/inkstitch/blob/main/lib/elements/satin_column/satin_column.py
- https://github.com/inkstitch/inkstitch/blob/main/lib/utils/settings.py
- https://github.com/inkstitch/inkstitch/blob/main/lib/stitch_plan/stitch_plan.py
- docs/emb_svg_format.md
- docs/embroidery_algorithm_analysis.md