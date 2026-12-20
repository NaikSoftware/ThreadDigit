# Typed elements (2026-12-07)

User feedback on the hybrid: no real element-type detection (eyes sewn as fur), satin rings and bar joins on
`shapes.png` full of wedges, whiskers not plain run stitches — "everything turns into mush". Wanted: classify
elements first, then hard Ink/Stitch-like rules per type, no randomness inside a typed element.

## What changed

`typed.py` (new, no rng anywhere):

- **Flat art objects**: watershed on the Lab gradient (dE/px) from edge-free seeds, adjacent near-equal colours
  merged, so a radial gradient is one object and two touching colours are two. Lines (w90 <= 1.3 mm) are lifted
  out first; the pixels under them take the neighbouring object's label (0.4 mm opening removes bumps), so a ring
  crossed by lines stays one ring.
- **Type per object from geometry**: line, ring (1 hole, uniform width <= 7 mm), satin (elongated, uniform width),
  dot (<= 3 mm), gradient (colour spread > 10 dE), fill. `<out>_types.png` shows the map.
- **Satin** = rails + rungs. Open band: skeleton longest path, ends where it narrows dropped and re-extended
  straight (corner spurs and oblique cuts were the fanned "wedges"), normals from an axis smoothed over the band
  width, half-widths by marching. Ring: radial rails when outline and hole are star-shaped around the hole
  (target rings, iris round pupil), else the skeleton's longest cycle. Rung spacing by Ink/Stitch's rule (0.4 mm
  across the previous rung on either rail), short-stitch inset 15 % where a rail's points are < 0.25 mm apart,
  pull compensation per side from the element's area, centre-walk underlay > 1.5 mm, contour underlay > 4 mm.
- **Run / bean**: Ink/Stitch-style greedy resample (<= 2.5 mm, <= 0.15 mm deviation); flat-art lines bean.
- **Tatami**: base rows; a section is split where a row end jumps > 0.8 mm (no diagonal turn across the fill).
- **Gradient**: one tatami per palette shade at one angle; shade bands with a hole (radial gradient) use a
  contour fill (inward offsets every 0.35 mm).
- **Line z-order**: a line thread whose lines all lie on fills is sewn first and the fills leave a corridor
  (grass ticks, rays, outlines); lines over satin/rings/fabric are sewn last, on top.

Photos (`generate.py` hybrid): `typed.feature_elements` finds features generically — colour standing out from
its 4 mm and 8 mm surroundings (plain dE and chroma x2), compact (hull solidity >= 0.75, elongation <= 3,
2..400 mm2), inside the subject, not a crowd, dE >= 27 unless it has a nested part. Feature = convex hull; nested
parts = much darker / brighter cores away from the outline (pupil, catchlight); dark bits on the outline (eyelid
line) go back to the fur. Only features with a central nested core and one dominant colour are typed (core offset
<= 0.6 of the hull radius, median colour spread over the hull <= 16 dE, own colour >= 60 % of the hull): plain
patches turned out to be petal shadows and hair highlights as often as noses, layered eyes (husky, girl) broke the
radial satin, and an off-centre speck in a white husky patch fanned out. Typed features are carved out of the fur
lattice and sewn as radial satin round the pupil, in dedicated threads the fur may not use (a shared thread made
fur strands travel into the iris on top). Whiskers/ridge lines get their own
thread, sewn LAST, as running stitch root -> tip -> root.

## Root causes found

- Ring wedges: the skeleton was split at junctions into branches, each sewn as its own column; lines crossing the
  ring cut it further. Fixed by one centreline per object (longest cycle / longest path) and line completion.
- Bar-end fans: the longest skeleton path ends in a corner spur or bends into an oblique cut.
- Eyes missed by palette components: K=7 palette has no iris colour; local-contrast detection finds them.
- Long diagonal connectors across the iris: the new iris thread was also used by fur strands; feature-only
  threads are now excluded from the fur.

## Open

- Flat-art trims: illustration 10 -> ~30 with the 0.8 mm section split (18 without it, but diagonal turns come
  back). Needs Ink/Stitch's auto-fill routing (rows + outline graph, Euler path, travel along the outline under
  rows not yet sewn).
- Pupils are a little short (opening + blur); catchlights often below 0.3 mm2.
- Whisker detection (`find_lines`) finds about 16 pieces on the cat; many whiskers are still missed.
- Layered eyes (husky, girl), noses and mouths stay in the fur: needs decomposition into stacked parts and a
  test that tells a flat patch from shading.
- Rose de_mean 22 in eval_fidelity is a metric/mask issue present before this round (backup gallery gives 22.2 too).
