import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np

from learned_guide import blend_axes, crop_grid, load_moments, resolve_guide, routing_regressions


def distance_between_axes(a, b):
    return abs((a - b + np.pi / 2) % np.pi - np.pi / 2)


class LearnedGuideTest(unittest.TestCase):
    def test_rotates_toward_supported_guide_only_inside_complex_fill(self):
        native = np.zeros((1, 4))
        coherence = np.array([[0., 0., 0., 1.]])
        moments = np.array([[[0., 0., 0., 0.]], [[1., 1., 0., 1.]], [[1., 1., 0., 1.]]])
        result, weight = blend_axes(native, coherence, moments, np.array([[True, False, True, True]]), 0.4)
        self.assertGreater(result[0, 0], result[0, 3])
        self.assertGreater(result[0, 3], 0)
        np.testing.assert_array_equal(result[0, 1:3], [0., 0.])
        self.assertEqual(weight[0, 1], 0.)

    def test_axis_wrap_has_no_ninety_degree_artifact(self):
        native = np.radians([[179.]])
        theta = np.radians(1.)
        moments = np.array([[[np.cos(2 * theta)]], [[np.sin(2 * theta)]], [[1.]]])
        result, _ = blend_axes(native, np.zeros_like(native), moments, np.ones_like(native, dtype=bool), 0.5)
        self.assertLess(distance_between_axes(result[0, 0], 0.), 1e-8)

    def test_zero_strength_returns_native_angles_exactly(self):
        native = np.radians([[179., 0., 90.]])
        moments = np.ones((3, *native.shape))
        result, weights = blend_axes(native, np.zeros_like(native), moments, np.ones_like(native, dtype=bool), 0)
        np.testing.assert_array_equal(result, native)
        np.testing.assert_array_equal(weights, np.zeros_like(native))

    def test_non_square_crop_has_correct_y_axis_ratio(self):
        mask = np.zeros((32, 64), bool)
        mask[5:25, 10:50] = True
        self.assertEqual(crop_grid(mask, 0, 101), ((10, 5, 50, 25), (1., 0.5)))

    def test_registration_flips_y_and_ignores_ridge_layer(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            shape = (40, 80)
            mask = np.ones(shape, np.uint8) * 255
            cv2.imwrite(str(root / "mask.png"), mask)
            cv2.imwrite(str(root / "image.png"), mask)
            np.savez(root / "pattern.npz", scale_mm=80., stroke_layers=[0, 2],
                     stroke_0000=[[0.25, 0.32], [0.28, 0.35]], stroke_0001=[[0.70, 0.05], [0.73, 0.08]])
            sha = lambda n: hashlib.sha256((root / n).read_bytes()).hexdigest()
            (root / "sample.json").write_text(json.dumps({
                "source": {"image_sha256": sha("image.png")},
                "sha256": {"pattern.npz": sha("pattern.npz"), "mask.png": sha("mask.png")},
                "config_paper": {"mm": 80, "margin": 0, "grid": 101, "max_stitch_mm": 6},
            }))
            moments, _ = load_moments(root, root / "image.png", shape, 1.)
            self.assertGreater(float(moments[2, :20, :30].max()), 0.1)
            self.assertLess(float(moments[1, :20, :30].min()), -0.1)
            self.assertFalse(np.any(moments[:, :, 45:]))
            with (root / "image.png").open("ab") as image:
                image.write(b"x")
            with self.assertRaisesRegex(ValueError, "does not match"):
                load_moments(root, root / "image.png", shape, 1.)


    def test_discovers_exact_image_in_archive_without_requiring_same_filename(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            image = root / "renamed.jpg"
            image.write_bytes(b"exact bytes")
            archive = root / "patterns.zip"
            meta = {"source": {"image_sha256": hashlib.sha256(image.read_bytes()).hexdigest()}}
            with ZipFile(archive, "w") as z:
                z.writestr("original/sample.json", json.dumps(meta))
                z.writestr("original/mask.png", b"mask")
                z.writestr("original/pattern.npz", b"pattern")
                z.writestr("original/preview.svg", b"not required")
            with resolve_guide(image, archive=archive) as (guide, source):
                self.assertEqual(source, "archive")
                self.assertEqual(sorted(p.name for p in guide.iterdir()), ["mask.png", "pattern.npz", "sample.json"])
            self.assertFalse(guide.exists())
            image.write_bytes(b"changed pixels")
            with resolve_guide(image, archive=archive) as result:
                self.assertEqual(result, (None, None))

    def test_guide_resolution_prefers_explicit_then_adjacent_folder(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            image = root / "cat.jpg"
            sidecar = root / "cat.jpg.ea-guide"
            sidecar.mkdir()
            explicit = root / "custom"
            with resolve_guide(image, explicit=explicit) as result:
                self.assertEqual(result, (explicit, "explicit"))
            with resolve_guide(image) as result:
                self.assertEqual(result, (sidecar, "sidecar"))

    def test_routing_guard_never_trades_extra_cuts_for_other_improvements(self):
        base = {"trims": 8, "color_changes": 10, "jumps_over_auto_trim": 3, "too_long": 0}
        for key in base:
            with self.subTest(key=key):
                self.assertEqual(routing_regressions(base, {**base, key: base[key] + 1}), [key])
        self.assertEqual(routing_regressions(base, {**base, "trims": 7}), [])
        self.assertEqual(routing_regressions(base, base), [])


if __name__ == "__main__":
    unittest.main()
