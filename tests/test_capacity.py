import unittest

from tools.capacity import GIB, WEIGHTS, estimate, group, positive
from tools.stage_check import SHARD_COUNTS, assess, synthetic_counterexamples


class CapacityTests(unittest.TestCase):
    def test_mixed_group_removes_one_largest_device(self):
        e = estimate([group("40x6"), group("20x14")], WEIGHTS["upstream"], 10, 1)
        self.assertEqual((e.usable, e.after_loss), (520, 506))
        self.assertAlmostEqual(e.required, 475.25085, places=5)
        self.assertAlmostEqual(e.seconds, 408.23737, places=5)

    def test_desktop_bottleneck(self):
        e = estimate([group("1x5.5")], 1_000_000_000, 10, 1)
        self.assertEqual((e.usable, e.after_loss, e.seconds), (5.5, 0, 8))

    def test_fits_until_one_device_leaves(self):
        e = estimate([group("2x8")], 16 * GIB, 1, 1)
        self.assertEqual(e.usable, e.required)
        self.assertLess(e.after_loss, e.required)

    def test_small_pool_shortfall(self):
        e = estimate([group("50x6")], WEIGHTS["Q2_K"], 10, 1)
        self.assertLess(e.usable, e.required)
        self.assertGreater(e.usable, WEIGHTS["Q2_K_S"] / GIB)

    def test_invalid_groups(self):
        for text in ("", "1", "-1x8", "0x10", "1x0", "1x-8", "1xinf", "2x8x2"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                group(text)

    def test_invalid_rates(self):
        for text in ("0", "-1", "inf", "nan", "bad"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                positive(text)

    def test_empty_pool_is_rejected(self):
        with self.assertRaises(ValueError):
            estimate([], WEIGHTS["Q2_K_S"], 10, 1)

    def test_counterexample_total_fits_but_shard_does_not(self):
        cases = synthetic_counterexamples()
        self.assertEqual(len(cases), 2)
        for variant, groups, placement in cases:
            with self.subTest(variant=variant):
                self.assertEqual(placement.variant, variant)
                self.assertTrue(placement.fits_total)
                self.assertFalse(placement.fits_stage)
                self.assertEqual(placement.verdict, "STAGE_TOO_LARGE")
                self.assertGreater(placement.avg_shard_gib, placement.max_device_gib)
                self.assertGreater(placement.usable, placement.required)

    def test_upstream_average_shard_exceeds_8_gib_card(self):
        p = assess([(60, 8.0)], WEIGHTS["upstream"], 10, 1,
                   "upstream", SHARD_COUNTS["upstream"])
        self.assertTrue(p.fits_total)
        self.assertFalse(p.fits_stage)
        self.assertAlmostEqual(p.avg_shard_gib, 475.25085 / 48, places=5)

    def test_explicit_stage_and_overhead_reserve(self):
        p = assess([(80, 6.0)], WEIGHTS["Q2_K_S"], 10, 1,
                   "Q2_K_S", 6, stage_gib=5.0, overhead_gib=1.5)
        self.assertEqual(p.max_device_gib, 4.5)
        self.assertEqual(p.verdict, "STAGE_TOO_LARGE")
        with self.assertRaises(ValueError):
            assess([(40, 6.0)], WEIGHTS["Q2_K_S"], 10, 1,
                   "Q2_K_S", 6, stage_gib=0)
        with self.assertRaises(ValueError):
            assess([(40, 6.0)], WEIGHTS["Q2_K_S"], 10, 1,
                   "Q2_K_S", 6, overhead_gib=-1)

    def test_screen_pass_and_loss_shortfall(self):
        p = assess([(40, 6.0), (20, 14.0)], WEIGHTS["upstream"], 10, 1,
                   "upstream", 48, stage_gib=10.0)
        self.assertEqual(p.verdict, "SCREEN_PASS")
        self.assertAlmostEqual(p.loss_margin, 30.74915, places=4)
        q = assess([(50, 6.0)], WEIGHTS["Q2_K"], 10, 1, "Q2_K", 6, stage_gib=5.0)
        self.assertEqual(q.verdict, "BUDGET_SHORTFALL")
        r = assess([(48, 10.0)], WEIGHTS["upstream"], 10, 1,
                   "upstream", 48, stage_gib=9.5)
        self.assertEqual(r.verdict, "LOSS_SHORTFALL")
