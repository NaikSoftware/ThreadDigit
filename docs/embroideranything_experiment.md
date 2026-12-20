# EmbroiderAnything import experiment

This is an **offline importer**, not a second generator in the Flutter app.
The app's existing photo algorithm is unchanged. ThreadDigit does not bundle
the upstream code or models; the [upstream project][upstream] has separate
noncommercial code and model terms. The original CLI uses CUDA and DINOv3 weights.
Only run it in an eligible research setup.

## Results on all 22 samples

The [3D comparison](../spike/hand_stitch/comparison/) includes a standalone
HTML viewer, a PDF, stitch statistics and the input archives for the importer.
It uses an offline CPU adaptation of the authors' inference pipeline.
The hand_stitch designs are 120 mm wide. EmbroiderAnything uses a masked crop
with a 99 mm long side. These different dimensions affect stitch counts.

The paper setting leaves the palette unrestricted. To inspect a design from
`patterns.zip`, set `--color-limit` to its `paper_unique_rgb8` value in
[`stitch-stats.csv`](../spike/hand_stitch/comparison/stitch-stats.csv).
The archive also contains the converted `paper.emb.svg` for each sample.

## Try one photo

On a machine where upstream is installed, run its CLI from its checkout with
one photo, an optional white-on-black subject mask, and the provided palette:

```sh
python -m embroidery --image pet.jpg --mask mask.png --outdir out \
  --config.mm 100 --config.palette-file data/palettes/mettler-polysheen-best-8.json
```

From the ThreadDigit checkout, using Python 3.10+ with NumPy installed:

```sh
python tools/embroideranything_to_emb_svg.py /path/to/out/pet/pattern.npz pet.emb.svg
```

The converter keeps the physical scale and converts world Y-up coordinates
to SVG Y-down millimeters. It crops the SVG canvas to the stitch bounds.
Each stroke becomes a separate manual stitch element, with its own trim
marker. On the **Photo to Embroidery** screen, choose **Import stitches (.emb.svg)**
to see the flat stitch preview and stitch, color and sequence counts. The Dart importer uses the existing
`StitchSequence` model. This preview is for comparison, not machine export.

Layers are kept in order; strokes within a layer are kept in archive order.
This is not the same as upstream's machine-file routing or trim handling.
Color blocks are consecutive runs in this preview, not physical spool swaps.
RGBs are preserved, but catalog identities are not inferred. The importer
rejects more than eight colors by default rather than remapping them, which
would make the comparison misleading.

Compare the same crop and physical size in both approaches. Look at fur
direction and coverage, and record colors, sequences, and listed color
blocks separately. Inspect the design and test on scrap fabric before any
production run. The CPU-only importer tests use synthetic data and do not
validate upstream inference or machine behavior.

[upstream]: https://github.com/rbischof/EmbroiderAnything
