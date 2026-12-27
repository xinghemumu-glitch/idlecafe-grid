import unittest

from tools.capacity import GIB, WEIGHTS, estimate, group, positive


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
