import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter_test/flutter_test.dart';
import 'package:thread_digit/algorithm/services/external_stitch_import.dart';

void main() {
  final folder = Platform.environment['EA_CASES'];
  if (folder == null) {
    throw StateError('Set EA_CASES to the test input folder');
  }
  final cases = Directory(folder).listSync().whereType<Directory>().toList()..sort((a, b) => a.path.compareTo(b.path));
  if (cases.isEmpty) {
    throw StateError('No archives to check');
  }
  for (final dir in cases) {
    final path = dir.path;
    test('NPZ to Flutter geometry $path', () {
      final expected = jsonDecode(File('$path/expected.json').readAsStringSync()) as Map<String, dynamic>;
      final svg = File('$path/design.emb.svg').readAsStringSync();
      final actual = const ExternalStitchImport().read(svg);
      final sequences = expected['sequences'] as List;
      const toleranceMm = 1e-6;
      expect(actual.dimensions.width, closeTo(expected['size'][0], toleranceMm));
      expect(actual.dimensions.height, closeTo(expected['size'][1], toleranceMm));
      expect(actual.threads.length, expected['colors']);
      expect(actual.sequenceCount, sequences.length);
      expect(expected['trim_markers'], sequences.length);
      // The current Flutter preview carries coordinates and RGB but no machine trim commands.
      final noTrims = svg.replaceAll('inkstitch:trim_after="true"', 'inkstitch:trim_after="false"');
      expect(noTrims, isNot(svg));
      final second = const ExternalStitchImport().read(noTrims);
      expect(second.sequences, orderedEquals(actual.sequences));
      var maxError = 0.0;
      var vertices = 0;
      for (var i = 0; i < sequences.length; i++) {
        final wanted = sequences[i];
        final seq = actual.sequences[i];
        expect(seq.isValid, isTrue, reason: 'sequence $i');
        expect([seq.color.red, seq.color.green, seq.color.blue], orderedEquals(wanted['rgb'] as List));
        final xy = wanted['xy'] as List;
        expect(seq.stitchCount, xy.length - 1);
        for (var j = 0; j < xy.length; j++) {
          final point = j == 0 ? seq.stitches.first.start : seq.stitches[j - 1].end;
          final delta = math.Point<double>(xy[j][0], xy[j][1]).distanceTo(point);
          if (!delta.isFinite || delta > toleranceMm) {
            fail('sequence $i vertex $j error $delta mm');
          }
          maxError = math.max(maxError, delta);
          vertices++;
        }
      }
      expect(actual.totalStitches, vertices - sequences.length);
      File('$path/result.json').writeAsStringSync(
        jsonEncode({
          'archive_sha256': expected['archive_sha256'],
          'vertices': vertices,
          'sequences': sequences.length,
          'max_error_mm': maxError,
          'colors': actual.threads.length,
          'trim_markers': expected['trim_markers'],
          'accepted_by_default': expected['accepted_by_default'],
        }),
      );
    });
  }
}
