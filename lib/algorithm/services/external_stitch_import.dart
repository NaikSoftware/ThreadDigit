import 'package:thread_digit/algorithm/models/embroidery_pattern.dart';
import 'package:thread_digit/algorithm/models/stitch_sequence.dart';
import 'package:thread_digit/colors/model/thread_color.dart';
import 'package:thread_digit/embroidery_format/model/elements/manual_stitch_element.dart';
import 'package:thread_digit/embroidery_format/reader/emb_svg_reader.dart';

/// Imports manual stitch paths for comparison, without requiring the source generator.
class ExternalStitchImport {
  const ExternalStitchImport();

  EmbroideryPattern read(String svg) {
    final document = const EmbSvgReader().read(svg);
    final size = document.dimensions;
    if (!size.isFinite || size.isEmpty || document.elements.isEmpty) {
      throw const FormatException('Expected a non-empty stitch design with a positive size.');
    }

    final threads = <String, ThreadColor>{};
    final sequences = <StitchSequence>[];
    for (final element in document.elements) {
      if (element is! ManualStitchElement || element.points.length < 2) {
        throw const FormatException('This import only accepts manual stitch paths.');
      }
      if (element.points.any((point) => !point.x.isFinite || !point.y.isFinite)) {
        throw const FormatException('Stitch coordinates must be finite.');
      }
      final threadId = element.threadId;
      if (threadId == null || !document.metadata.threads.containsKey(threadId)) {
        throw const FormatException('A stitch path references a missing thread.');
      }
      threads[threadId] = element.color;
      sequences.add(element.toSequence());
    }

    return EmbroideryPattern(
      sequences: List.unmodifiable(sequences),
      dimensions: size,
      threads: Map.unmodifiable(threads),
    );
  }
}
