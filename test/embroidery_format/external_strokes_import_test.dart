import 'dart:io';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:thread_digit/algorithm/photo_to_embroidery_page.dart';
import 'package:thread_digit/algorithm/services/external_stitch_import.dart';

void main() {
  testWidgets('offers external stitch import on the photo screen', (tester) async {
    await tester.pumpWidget(const MaterialApp(home: PhotoToEmbroideryPage()));
    expect(find.text('Import stitches (.emb.svg)'), findsOneWidget);
  });

  test('imports an external research pattern as ordered continuous stitch sequences', () async {
    final svg = await File('test/fixtures/external_strokes.emb.svg').readAsString();
    final pattern = const ExternalStitchImport().read(svg);
    expect(pattern.dimensions, const Size(100, 50));
    expect(pattern.threads.keys, ['t1', 't2']);
    final sequences = pattern.sequences;
    expect(sequences.map((sequence) => sequence.threadId), ['t1', 't2', 't1']);
    expect(sequences.map((sequence) => sequence.stitchCount), [1, 2, 1]);
    expect(sequences.first.stitches.single.start, const Point<double>(0, 50));
    expect(sequences.first.stitches.single.end, const Point<double>(25, 0));
    expect(sequences[1].stitches.first.end, sequences[1].stitches.last.start);
    expect(sequences.last.stitches.single.start, const Point<double>(50, 50));
  });

  test('rejects a stitch path without a thread in the palette', () async {
    final svg = await File('test/fixtures/external_strokes.emb.svg').readAsString();
    expect(
      () => const ExternalStitchImport().read(svg.replaceFirst('emb:threadId="t1"', 'emb:threadId="missing"')),
      throwsFormatException,
    );
  });
}
