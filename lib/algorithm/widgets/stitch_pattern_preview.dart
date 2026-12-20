import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:thread_digit/algorithm/models/embroidery_pattern.dart';

/// A flat preview of needle paths. Disconnected sequences are never linked.
class StitchPatternPreview extends CustomPainter {
  const StitchPatternPreview(this.pattern);

  final EmbroideryPattern pattern;

  @override
  void paint(Canvas canvas, Size size) {
    if (size.isEmpty || pattern.dimensions.isEmpty) return;
    final scale = math.min(size.width / pattern.dimensions.width, size.height / pattern.dimensions.height);
    canvas.save();
    canvas.clipRect(Offset.zero & size);
    canvas.translate(
      (size.width - pattern.dimensions.width * scale) / 2,
      (size.height - pattern.dimensions.height * scale) / 2,
    );
    canvas.scale(scale);
    final paint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round
      ..strokeWidth = 0.25;
    for (final sequence in pattern.sequences) {
      if (sequence.stitches.isEmpty) continue;
      final path = Path()..moveTo(sequence.stitches.first.start.x, sequence.stitches.first.start.y);
      for (final stitch in sequence.stitches) {
        path.lineTo(stitch.end.x, stitch.end.y);
      }
      final color = sequence.color;
      paint.color = Color.fromARGB(255, color.red, color.green, color.blue);
      canvas.drawPath(path, paint);
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(StitchPatternPreview oldDelegate) => !identical(pattern, oldDelegate.pattern);
}
