# audit:dart-algorithm

I read the code and checked the main claims with two scratch `flutter test` probes. All probe files are under /tmp/claude-1000/s/648573980996/scratchpad/ and no repo files were edited. The existing image-to-stitches pipeline does not work. Coordinates are pixels throughout, but the parameters and getters call them mm. Nothing models jumps or trims, and three foundation processors have bugs I confirmed by running them. Only lib/embroidery_format is solid enough to keep as is.

CONFIRMED BUGS (probes ran):
1. `GradientComputer.computeGradients` calls `img.grayscale(input)`, which changes the image in place in image 4.5.4. The pipeline passes `processedImage` to it, so that image turns gray before k-means runs: a pixel of 200,30,30 became 70,70,70. Every thread the service picks therefore comes out gray.
2. `StructureTensorAnalyzer` returns orientations biased toward 0°:
   - vertical stripes: 0° (this is the gradient normal, not the strand direction)
   - horizontal stripes: 0.2° / 179.9° (should be 90°)
   - 45° diagonal stripes: 176° (coherence 0.35)
   The cause is `GradientComputer` smoothing the angle θ as a unit vector instead of 2θ. Opposite gradients cancel and flat pixels vote for 0°. The tensor is then rebuilt from that smoothed angle and a separately smoothed magnitude, not from raw gx²/gxgy/gy². Even where it is right, it returns the λ1 eigenvector (across strands), and `ThreadFlowAnalyzer` uses that unrotated as the stitch direction. The borders (about 18 px) get orientation 0 and coherence 0 because the convolutions skip edge pixels.
3. `FloydSteinbergDitherer._colorDistance` has an operator-precedence bug: `a & 0xff - b & 0xff` parses as `a & (0xff-b) & 0xff`. Gray 128 with a palette of [black, white, gray 120] maps to white.
4. `ThreadFlowAnalyzer._applySmoothingFilter` makes the same θ-instead-of-2θ mistake.

TRIM AND STITCHABILITY (probe on a 64×64 synthetic image, then `EmbroideryDocument.fromPattern`):
- **Silk shading:** 10 sequences, only 1 continuous (`isValid`). The largest gap between one stitch's end and the next stitch's start is 11.1 units. All 10 elements get `trimAfter`. 4 different RGB values appear inside one thread colour, because the engine changes each stitch's colour (colour temperature, "atmospheric" lerp). A machine cannot change colour mid-thread.
- **Sfumato:** 5 sequences, the largest gap is 62.5 units (across the whole image), and all 5 are trimmed. Its colours are invented (`code_SF$i`, lerped, not from any catalogue). Its analysis arrays hold (w-2)(h-2) entries but are indexed with `y*w+x`, so lookups are misaligned. Every stitch is a separate dot with no connection to the next.
- **Export:** `ManualStitchElement.fromSequence` defaults to `trimAfter=true`, so every sequence gets a trim. It also keeps only `first.start` plus each stitch's end, so stitches in non-continuous sequences are exported with different geometry. `Stitch` and `StitchSequence` have no jump or trim concept. `EmbroideryPattern.threadChanges` is `threads.length-1` regardless of order.
- **Units:** stitch lengths of 2.9–5.8 come straight from `minStitchLength`/`maxStitchLength` (1–12, documented as mm) but are applied in pixel space. On a 1024 px image at about 100 mm that is roughly 0.1 mm per pixel, so stitches would be 0.1–1.2 mm, below the safe minimum. No px→mm scale exists in `lib/algorithm`. The service also sets the pattern size from the original `uiImage` while the stitches are in the resized image (≤1024 px).
- **Placeholder scores and randomness:** the sfumato and silk quality scores are hardcoded placeholders. `ArtisticMath.applyThreadTension` uses an unseeded `Random()`, so output is not deterministic even though a comment says it is.

SERVICE (`photo_to_embroidery_service.dart`):
- The colour masks are fixed at 256×256 striped patterns (`index%2`, `index%3`), not real colour regions. Any image that is not exactly 256×256 after preprocessing fails the engines' size check. I confirmed the failure ("Input dimensions must match"), and the service swallows it with `if (isSuccess)`, returning an empty pattern as a success.
- Sfumato sequences use invented `ThreadColor`s. Equality compares name, code, RGB and catalogue, and `_optimizeStitchSequences` only loops over the matched thread colours, so all sfumato output is dropped.
- The flow and opacity analysis runs on the dithered image, which is per-pixel speckle.

**K-means:** plain Lloyd in LAB with Euclidean (CIE76) distance and an unseeded `Random`, so results change between runs. Each iteration loops over all pixels once per cluster to update centres, and it keeps every member pixel's colour. The "fewer unique colors" check actually counts pixels. The maths is correct but slow. It is usable for picking a palette if seeded and sampled. The Python spike would use sklearn anyway.

**Opacity controller:** "depth" is mostly a heuristic, `y/height` plus saturation and coherence. The S-curve is `pow(x, 1.0)`, i.e. linear. The output is a luminance-derived density map with noise, not a physical density control.

**FORMAT (keep):** `EmbSvgWriter` and `EmbSvgReader` are clean, and the writer round-trip passed. API:
- `EmbroideryDocument(dimensions: Size(mmW, mmH), elements: [...], metadata: EmbroideryMetadata(name:, threads: {'t0': ThreadColor(...)}))`
- Element classes: `ManualStitchElement(points: List<math.Point<double>>, color:, threadId:, trimAfter:, stopAfter:, params:, customParams:)`, `RunningStitchElement` (same, `params` like `{'running_stitch_length_mm':'2','bean_stitch_repeats':'1'}`), `FillElement(boundary, holes, photoStitch)`, `SatinColumnElement(rail1, rail2, rungs)`.
- `const EmbSvgWriter().write(doc)` returns a String; `writeToFile(doc, path)` writes it. `const EmbSvgReader().read(str)` and `readFile(path)` read it back.

Reader limits I confirmed:
- Only shapes that are direct children of `<svg>` are read; shapes inside `<g>` are silently dropped.
- Points written as `x y` pairs give 0 points.
- Path data without a space after the command (`M1,1`) gives empty rails.
- Colours are read only from the `stroke`/`fill` attributes, so `style=` is ignored.
- `bean_stitch_repeats` is stored as an opaque params entry. No Dart code expands it into stitches, and no Dart code converts elements into machine stitches (my grep found no consumer). Any expansion would have to happen in Ink/Stitch or in a future converter.

Exact writer output for one manual_stitch element and one bean line:
```
<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkstitch="http://inkstitch.org/namespace" xmlns:emb="http://thread-digit.app/embroidery/v1" width="100mm" height="80mm" viewBox="0 0 100 80" emb:version="2.0" emb:units="mm">
<metadata><emb:design name="cat" elementCount="2" widthMm="100" heightMm="80"><emb:palette>
<emb:thread id="t0" catalog="Madeira" code="1158" name="Fur Brown" rgb="#785028" percentage="100.0"/>
<emb:thread id="t1" catalog="Madeira" code="1000" name="Black" rgb="#000000" percentage="100.0"/></emb:palette></emb:design></metadata>
<polyline emb:elementType="manual_stitch" emb:threadId="t0" inkstitch:stroke_method="manual_stitch" points="10,10 12.5,11 15,12.2" fill="none" stroke="#785028" stroke-width="0.3" stroke-linecap="round" stroke-linejoin="round"/>
<polyline emb:elementType="line" emb:threadId="t1" inkstitch:running_stitch_length_mm="2" inkstitch:bean_stitch_repeats="1" inkstitch:trim_after="true" inkstitch:stroke_method="running_stitch" points="40,40 55,38" fill="none" stroke="#000000" stroke-width="0.3" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
```

**VERDICTS:**
- **keep:** `embroidery_format/*`. Change one thing: never rely on the `fromSequence` `trimAfter` default.
- **adapt:** `models/stitch.dart` and `stitch_sequence.dart` (add an explicit mm unit plus jump and trim flags, or skip them and build `ManualStitchElement` point chains directly); `kmeans_color_quantizer` (seed, subsample, use only for the palette); the `structure_tensor_analyzer` scaffolding (rewrite the core as noted in the rules); `gradient_computer` (the Sobel part is fine, the smoothing and the in-place grayscale are not); `DirectionField` (keep).
- **drop:** `sfumato_engine`, `silk_shading_engine`, `adaptive_opacity_controller`, `thread_flow_analyzer` (replace with a tensor-based tangent field), `floyd_steinberg_ditherer` (per-pixel speckle means many small colour islands and many trims, the opposite of what a machine wants; useful at most for a preview), `photo_to_embroidery_service` (fake masks, dropped output), and the `embroidery_pattern` `threadChanges` logic.

Not audited: `services/color_quantizer.dart`, `edge_detector.dart`, `color_spaces.dart`, `photo_to_embroidery_page.dart`; `image_preprocessor` and `preprocessing_pipeline` were only partly read.

## Rules
- Work in mm end to end. Choose a px→mm scale once (design width in mm / image width in px) and convert before generating stitches. Every existing engine mixes pixel coordinates with mm parameters (min 1.0, max 12.0 in EmbroideryParameters.defaultParameters).
- Stitch length limits for real machines: about 0.5 mm minimum (EmbroideryParameters itself warns below 0.5) and 12 mm maximum (it warns above 15). Running and travel stitches about 2–2.5 mm (Ink/Stitch default 2.5). Fur strand stitches probably 2–5 mm, eye and nose detail about 1–2 mm (my estimate, not from the code). Split anything longer than max.
- Fewer trims: make each thread colour one or a few long ManualStitchElement polylines. Hide travel runs under areas stitched later. Set trimAfter:false everywhere except the last element of a colour block. Never call ManualStitchElement.fromSequence without trimAfter:false, because its default is true.
- Element order in the file is stitching order. The format has no explicit jump element: two consecutive elements are joined by a jump, and the converter (Ink/Stitch) or the machine decides whether a long jump becomes a trim. So keep consecutive same-thread elements close together, or join them into one polyline.
- Do not vary the RGB of individual stitches inside one thread. Shading must come from switching to a different catalogue thread (a new colour block) or from changing stitch density and length, never from per-stitch colours. Silk shading currently does this.
- Fur direction: compute the structure tensor from raw Sobel gx,gy as Jxx=gx², Jxy=gx·gy, Jyy=gy². Gaussian-smooth the three components with a separable filter and clamp or reflect at the borders. Strand tangent = 0.5·atan2(2Jxy, Jxx−Jyy) + π/2. Smooth or average orientation fields only via (cos 2θ, sin 2θ). Do not reuse GradientComputer._applySmoothingFilter or ThreadFlowAnalyzer._applySmoothingFilter.
- Never pass caller images to GradientComputer or StructureTensorAnalyzer without copying them first (img.Image.from(image)). img.grayscale in image 4.5.4 changes the image in place, and PreprocessingPipeline currently turns processedImage gray this way.
- Do not use FloydSteinbergDitherer for regions: _colorDistance has the '& 0xff -' precedence bug. Even after fixing it, dithering breaks regions into per-pixel islands, which means many trims.
- Python .emb.svg emitter, root element: <svg xmlns="http://www.w3.org/2000/svg" xmlns:inkstitch="http://inkstitch.org/namespace" xmlns:emb="http://thread-digit.app/embroidery/v1" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}" emb:version="2.0" emb:units="mm">. Coordinates are absolute mm with Y pointing down. Do not use transforms.
- Python emitter, palette: <metadata><emb:design elementCount=.. widthMm=.. heightMm=..><emb:palette><emb:thread id="t0" catalog="Madeira" code="1158" name=".." rgb="#RRGGBB" percentage="100.0"/></emb:palette></emb:design></metadata>. An element's emb:threadId must equal a palette id; otherwise the reader falls back to the stroke hex with empty catalogue and code.
- Python emitter, shapes: write them as DIRECT children of <svg>, never inside <g>, because the reader silently drops shapes in groups. Polyline points as 'x,y x,y' (comma inside a pair, whitespace between pairs); 'x y x y' parses to 0 points silently. Path d must be spaced, 'M x,y L x,y', because 'M10,20' parses to empty. Use only absolute M, L and Z.
- Python emitter, manual stitch: <polyline emb:elementType="manual_stitch" emb:threadId="t0" inkstitch:stroke_method="manual_stitch" points="..." fill="none" stroke="#RRGGBB" stroke-width="0.3"/>. Every vertex is a needle drop. Colour goes in stroke and fill attributes, not style=. trim_after counts only as the literal inkstitch:trim_after="true".
- Whiskers (bean stitch): <polyline emb:elementType="line" inkstitch:stroke_method="running_stitch" inkstitch:running_stitch_length_mm="2" inkstitch:bean_stitch_repeats="1" points="..."/>. Dart keeps bean_stitch_repeats only as an opaque params entry and nothing expands it. For full control, write whiskers as manual_stitch with the bean already expanded (A,B,A,B then B→C...).
- Dart reader check: save as test/tools/emb_count_test.dart and run with `EMB_SVG=/abs/file.emb.svg flutter test test/tools/emb_count_test.dart` (a relative default path resolves from the project root). It must be a flutter test because the reader imports dart:ui. Verified in this session from the scratchpad copy. Code:
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:thread_digit/embroidery_format/model/elements/manual_stitch_element.dart';
import 'package:thread_digit/embroidery_format/reader/emb_svg_reader.dart';
void main() {
  test('count .emb.svg elements', () {
    final path = Platform.environment['EMB_SVG'] ?? 'docs/examples/sample.emb.svg';
    final doc = const EmbSvgReader().read(File(path).readAsStringSync());
    final counts = <String, int>{};
    for (final e in doc.elements) { counts[e.elementType] = (counts[e.elementType] ?? 0) + 1; }
    final needlePoints = doc.elements.whereType<ManualStitchElement>().fold<int>(0, (s, e) => s + e.points.length);
    final trims = doc.elements.where((e) => e.trimAfter).length;
    print('${doc.dimensions} threads=${doc.metadata.threads.length} $counts manualPoints=$needlePoints trims=$trims');
    expect(doc.elements, isNotEmpty);
  });
}
On the sample file it prints: Size(60.0, 45.0) threads=2 {fill: 1, satin_column: 1, line: 1} manualPoints=0 trims=3
- Python spike validation: after emitting, run the Dart reader check and compare its element counts and trim count against what Python wrote. A mismatch means elements were dropped silently (for example inside <g> or with the wrong points syntax).

## Risks
- Not verified: whether Ink/Stitch applies bean_stitch_repeats to stroke_method=manual_stitch, and whether it accepts <polyline> as a stroke. To be safe, pre-expand bean stitches into manual points.
- Not verified: how Ink/Stitch or the target machine turns jumps between consecutive same-colour elements into trims (Ink/Stitch's collapse and min-jump settings, machine auto-trim threshold). The trim count depends on the converter, not only on trim_after.
- No Dart code converts elements to machine stitches (DST/PES) or expands running_stitch/bean/fill/satin; my grep found no consumer. Producing a machine file depends on Ink/Stitch or a converter that has not been written.
- The engine probe used a 64×64 synthetic gradient. Trim and sequence counts on real 1024 px photos will be much larger. The figures show the structure of the problem, not production numbers.
- Not audited: services/color_quantizer.dart, processors/edge_detector.dart, utils/color_spaces.dart, photo_to_embroidery_page.dart, the rest of image_preprocessor and preprocessing_pipeline, and docs/architecture/. Existing tests were not run; they may assert the buggy behaviour (for example the hardcoded quality scores).
- The structure tensor fix (raw gx·gy tensor, 2θ smoothing, tangent = normal + 90°) is a recommendation and has not been implemented or tested here.

## Sources
- lib/algorithm/techniques/sfumato_engine.dart
- lib/algorithm/techniques/silk_shading_engine.dart
- lib/algorithm/techniques/thread_flow_analyzer.dart
- lib/algorithm/techniques/adaptive_opacity_controller.dart
- lib/algorithm/processors/structure_tensor_analyzer.dart
- lib/algorithm/processors/gradient_computer.dart
- lib/algorithm/processors/kmeans_color_quantizer.dart
- lib/algorithm/processors/floyd_steinberg_ditherer.dart
- lib/algorithm/processors/preprocessing_pipeline.dart (processImage only)
- lib/algorithm/processors/image_preprocessor.dart (params and resize only)
- lib/algorithm/services/photo_to_embroidery_service.dart
- lib/algorithm/models/stitch.dart
- lib/algorithm/models/stitch_sequence.dart
- lib/algorithm/models/embroidery_pattern.dart
- lib/algorithm/models/embroidery_parameters.dart
- lib/algorithm/models/direction_field.dart
- lib/algorithm/utils/artistic_math.dart (applyThreadTension, calculateArtisticStitchLength)
- lib/algorithm/utils/color_conversion_utils.dart (labDistance)
- lib/colors/model/thread_color.dart
- lib/embroidery_format/emb_svg_constants.dart
- lib/embroidery_format/model/embroidery_document.dart
- lib/embroidery_format/model/embroidery_element.dart
- lib/embroidery_format/model/embroidery_metadata.dart
- lib/embroidery_format/model/elements/manual_stitch_element.dart
- lib/embroidery_format/model/elements/running_stitch_element.dart
- lib/embroidery_format/model/elements/fill_element.dart
- lib/embroidery_format/model/elements/satin_column_element.dart
- lib/embroidery_format/writer/emb_svg_writer.dart
- lib/embroidery_format/reader/emb_svg_reader.dart
- docs/emb_svg_format.md
- docs/examples/sample.emb.svg
- test/embroidery_format/emb_svg_round_trip_test.dart (first 80 lines)
- ~/.pub-cache/hosted/pub.dev/image-4.5.4/lib/src/filter/grayscale.dart
- /tmp/claude-1000/s/648573980996/scratchpad/audit_probe_test.dart (probe: grayscale mutation, ditherer, reader edge cases)
- /tmp/claude-1000/s/648573980996/scratchpad/audit_probe2_test.dart (probe: tensor orientation, engine trims, writer output)
- /tmp/claude-1000/s/648573980996/scratchpad/emb_count_test.dart (verified reader snippet)