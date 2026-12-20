import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np

from embroideranything_to_emb_svg import EMB, INK, SVG, attr, convert

HERE = Path(__file__).resolve().parent
FIXTURE = HERE.parent / 'test/fixtures/external_strokes.emb.svg'


def sample(path, **overrides):
    arrays = {
        'scale_mm': 100,
        'stroke_colors': [[1, 0, 0], [0, 0, 1], [0, 0, 1]],
        'stroke_layers': [1, 0, 1],
        'stroke_0000': [[0.5, 0.5], [0.75, 0.5], [1, 0.5]],
        'stroke_0001': [[0, 0], [0.25, 0.5]],
        'stroke_0002': [[0.5, 0], [1, 0]],
    }
    np.savez(path, **(arrays | overrides))


class EmbroiderAnythingImportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / 'pattern.npz'
        self.output = Path(directory.name) / 'output.emb.svg'
        sample(self.source)

    def test_layer_order_continuity_scale_and_counts(self):
        tree, counts = convert(self.source)
        root = tree.getroot()
        self.assertEqual(root.get('viewBox'), '0 0 100 50')
        polylines = root.findall(attr(SVG, 'polyline'))
        self.assertEqual([p.get('stroke') for p in polylines], ['#0000FF', '#FF0000', '#0000FF'])
        self.assertEqual([p.get('points') for p in polylines], ['0,50 25,0', '50,0 75,0 100,0', '50,50 100,50'])
        self.assertTrue(all(p.get(attr(INK, 'trim_after')) == 'true' for p in polylines))
        self.assertEqual([p.get(attr(EMB, 'threadId')) for p in polylines], ['t1', 't2', 't1'])
        self.assertEqual(counts, {'colors': 2, 'sequences': 3, 'stitches': 4, 'color blocks': 3})

    def test_rejects_excess_colors(self):
        with self.assertRaisesRegex(ValueError, '2 colors'):
            convert(self.source, color_limit=1)

    def test_rejects_invalid_stroke(self):
        sample(self.source, stroke_0000=[[0, 0], [1, np.nan]])
        with self.assertRaisesRegex(ValueError, 'finite XY'):
            convert(self.source)

    def test_rejects_mismatched_layers(self):
        sample(self.source, stroke_layers=[0, 1])
        with self.assertRaisesRegex(ValueError, 'triplet and layer'):
            convert(self.source)

    def test_cli_matches_dart_fixture_without_overwriting(self):
        command = [sys.executable, str(HERE / 'embroideranything_to_emb_svg.py'), str(self.source), str(self.output)]
        result = subprocess.run(command, check=True, capture_output=True, text=True)
        self.assertIn('2 colors, 3 sequences, 4 stitches, 3 color blocks', result.stdout)
        self.assertEqual(self.output.read_bytes(), FIXTURE.read_bytes())
        self.assertEqual(subprocess.run(command, capture_output=True).returncode, 1)
        self.assertEqual(self.output.read_bytes(), FIXTURE.read_bytes())


if __name__ == '__main__':
    unittest.main()
