import unittest

from compare_learned_guide import reject_reasons


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        self.base = dict(trims=8, color_changes=10, too_long=0, visible_over6_mm=100., fabric=20.,
                         max_visible_run_mm=10., fabric_show_strict=0.03, de_mean_r=8., detail_corr_r=0.8)

    def test_rejects_extra_cuts_even_at_better_fidelity(self):
        self.assertIn("more trims", reject_reasons(self.base, dict(self.base, trims=9, de_mean_r=5.)))

    def test_accepts_better_detail_without_routing_penalty(self):
        self.assertEqual(reject_reasons(self.base, dict(self.base, trims=7, detail_corr_r=0.81)), [])

    def test_rejects_trading_cuts_for_visible_connections(self):
        guided = dict(self.base, trims=6, visible_over6_mm=125., de_mean_r=7.)
        self.assertIn("worse connective visible_over6_mm", reject_reasons(self.base, guided))

    def test_keeps_baseline_without_a_gain(self):
        self.assertIn("no meaningful fidelity gain", reject_reasons(self.base, self.base))


if __name__ == "__main__":
    unittest.main()
