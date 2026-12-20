# Default hybrid guidance for complex fills

Use EmbroiderAnything's texture direction as a hint, not its stitches.
The prototype reads the checked-in comparison archive and estimates local
tangents from just its carpet/top fill layers. It registers the sample's
mask crop to the original image, flips the Y axis, and mixes confident
axes into ThreadDigit's field. Weak or contradictory evidence fades out;
strong native texture keeps more of its own direction.

ThreadDigit still creates needle positions, chooses its own colors, and
routes with its existing one-block-per-thread policy. The guide is applied
after extracting and carving out typed photo details. Flat artwork
continues to go directly to the existing tatami, satin/ring, and running
stitch generators. Archive-derived tangents approximate the learned
direction field; they don't import watershed labels or replay the upstream
model. This is the Python spike; it doesn't change Dart generation.

## Use the default

From `spike/hand_stitch`, with the normal Python dependencies:

```sh
python generate.py samples/cat_vibrissae.jpg --width-mm 120 --out out/cat-hybrid
python generate.py samples/cat_vibrissae.jpg --width-mm 120 --no-ea-guide --out out/cat-native
```

For complex photos, the spike looks for a registered sidecar directory
next to the input (e.g. `cat.jpg.ea-guide/`), then for the exact image
bytes in `comparison/patterns.zip`. `--ea-guide SAMPLE_DIR` overrides
both sources. If no registered guide is available (e.g. a new photo with
no sidecar), it uses native directions; it doesn't download or run models.
Registration checks the photo, mask and pattern hashes before blending.
To register a new photo, see [the CPU runner](README.md#повторення-на-cpu)
and the sidecar format below.

The default strength is 0.2. When the guide contributes directions, the
spike also plans the same photo with native directions. It only exports
the hybrid if it doesn't increase trims, color changes, jumps above
the auto-trim threshold, or overlength stitches. This extra pass costs
time on matched photos. Inspect `learned_guide.applied` and
`learned_guide.routing_regressions` in the metrics JSON. The routing
guard is narrower than the diagnostic comparator below; it doesn't
guarantee that exposed connector length or visual quality will improve.

### Register a new photo

Run the CPU runner on the **original, unchanged** photo and its mask. Create
`photo.jpg.ea-guide/` with the resulting `pattern.npz`, the exact input mask
as `mask.png`, and a `sample.json` containing `source.image_sha256`,
`sha256["pattern.npz"]`, `sha256["mask.png"]` (SHA-256 of each file), and
`config_paper` (the `config` object from the CPU runner's `metrics.json`).
If the input mask wasn't a PNG, first convert it to PNG and pass that PNG
to the CPU runner. This is a one-time registration, not part of the
ThreadDigit CLI.

## Compare candidate strengths

From `spike/hand_stitch`:

```sh
work=$(mktemp -d)
python -m zipfile -e comparison/patterns.zip "$work/patterns"
python compare_learned_guide.py samples/cat_vibrissae.jpg \
  "$work/patterns/cat_vibrissae" --width-mm 120 --out "$work/cat-ab"
python -m unittest discover -p 'test_*learned_guide.py'
```

The comparator runs the baseline and strengths 0.2 and 0.4 on the same
full photo and physical frame. It records both adaptive RGB palettes. The
output includes all variants and `selected.emb.svg`. A candidate is
rejected if it adds trims or color changes, worsens measured coverage or
visible connectors beyond the stated diagnostic tolerances, or has no
fidelity gain in the native evaluator. Those scores are digital, not a
material or controller test. The original baseline is always available.

To inspect one candidate without the selection gate, run:

```sh
python generate.py samples/cat_vibrissae.jpg --width-mm 120 --ea-guide-unchecked \
  --ea-guide "$work/patterns/cat_vibrissae" --ea-guide-strength 0.2 \
  --out "$work/cat-guided"
```

No GPU or new model download is needed for these archived inputs. The
comparison does not bundle EmbroiderAnything code or weights.

## First matched runs

120 mm photo width, seed 7, same source frame per comparison. Native RGB
palettes remain adaptive. ΔE and detail correlation use the same refined
photo mask in the native evaluator. Trims are in the generated plan, not
observed cuts on a machine.

| Photo | Guide | Trims | Color changes | ΔE ↓ | Detail ↑ | Bare-fabric connectors (mm) ↓ | Gate |
|---|---:|---:|---:|---:|---:|---:|---|
| cat_vibrissae | off | 8 | 10 | 4.18 | 0.718 | 165 | reference |
| cat_vibrissae | 0.1 | 9 | 10 | 4.14 | 0.722 | 169 | more trims, no meaningful fidelity gain |
| cat_vibrissae | 0.2 | 8 | 10 | 4.11 | 0.725 | 176 | worse connective fabric |
| cat_vibrissae | 0.4 | 9 | 10 | 4.28 | 0.716 | 167 | more trims, worse connective max_visible_run_mm, no meaningful fidelity gain |
| husky | off | 14 | 10 | 4.23 | 0.914 | 370 | reference |
| husky | 0.2 | 17 | 11 | 4.12 | 0.907 | 378 | more trims, more color_changes, worse connective visible_over6_mm, worse connective max_visible_run_mm, worse colour or detail |
| husky | 0.4 | 10 | 11 | 4.27 | 0.905 | 389 | more color_changes, worse connective visible_over6_mm, worse connective fabric, worse connective max_visible_run_mm, worse colour or detail, no meaningful fidelity gain |

The shapes and illustration SVGs were byte-identical with and without the
guide. These are experimental spike results, not verified sew-outs.
