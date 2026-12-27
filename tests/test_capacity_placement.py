import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.capacity import (
    GIB,
    WEIGHTS,
    drop_largest,
    estimate,
    load_layer_bytes,
    place_layers,
    uniform_layer_bytes,
)

ROOT = Path(__file__).resolve().parents[1]


class PlacementTests(unittest.TestCase):
    def test_uniform_layers_sum_to_file_size(self):
        layers = uniform_layer_bytes(WEIGHTS["upstream"], 40)
        self.assertEqual(len(layers), 40)
        self.assertEqual(sum(layers), WEIGHTS["upstream"])
        self.assertLessEqual(max(layers) - min(layers), 1)

    def test_uniform_layers_reject_bad_input(self):
        for size, count in ((0, 4), (4, 0), (3, 4), (-1, 2)):
            with self.subTest(size=size, count=count), self.assertRaises(ValueError):
                uniform_layer_bytes(size, count)

    def test_total_budget_enough_but_single_layer_too_large(self):
        # 4 devices x 10 GiB = 40 GiB in total, three 11 GiB layers = 33 GiB.
        # Even the sum fits, yet no 11 GiB layer fits any single 10 GiB device.
        pools = [(4, 10.0)]
        layers = [11 * GIB] * 3
        self.assertGreater(40 * GIB, sum(layers))
        result = place_layers(pools, layers, "contiguous")
        self.assertFalse(result.ok)
        self.assertIn("layer 0", result.reason)
        self.assertEqual(sum(result.device_bytes), 0)
        self.assertEqual(result.device_layers, ((-1, -1),) * 4)

    def test_contiguous_fragmentation_while_splittable_succeeds(self):
        # Two 6 GiB devices and three 4 GiB layers: total 12 GiB == capacity.
        layers = [4 * GIB] * 3
        contiguous = place_layers([(2, 6.0)], layers, "contiguous")
        self.assertFalse(contiguous.ok)
        self.assertIn("layer 2", contiguous.reason)
        splittable = place_layers([(2, 6.0)], layers, "splittable")
        self.assertTrue(splittable.ok, splittable.reason)
        self.assertEqual(splittable.leftover_bytes, (0, 0))
        self.assertEqual(splittable.device_layers, ((0, 1), (1, 2)))

    def test_total_shortfall_fails_both_modes(self):
        layers = [5 * GIB, 5 * GIB, 5 * GIB]
        for mode in ("contiguous", "splittable"):
            with self.subTest(mode=mode):
                result = place_layers([(2, 6.0)], layers, mode)
                self.assertFalse(result.ok)
                self.assertIn("total shortfall", result.reason)

    def test_mixed_pool_contiguous_shortfall_despite_enough_total_bytes(self):
        # 40 devices x 6 GiB + 20 x 14 GiB = 520 GiB, and 40 uniform upstream
        # layers are ~11.88 GiB each.  A 6 GiB device cannot hold one layer and
        # a 14 GiB device holds only one, so at most 20 of 40 layers can be
        # placed contiguously even though the total budget looks sufficient.
        layers = uniform_layer_bytes(WEIGHTS["upstream"], 40)
        result = place_layers([(40, 6.0), (20, 14.0)], layers, "contiguous")
        self.assertFalse(result.ok)
        self.assertIn("layer 20", result.reason)
        self.assertEqual(len(result.device_bytes), 60)
        self.assertTrue(all(used == 0 for used in result.device_bytes[:40]))
        self.assertEqual(sum(1 for first, _ in result.device_layers if first >= 0), 20)
        self.assertEqual(sum(result.device_bytes), sum(layers[:20]))
        # Letting a layer be split across devices does fit the same 520 GiB pool.
        splittable = place_layers([(40, 6.0), (20, 14.0)], layers, "splittable")
        self.assertTrue(splittable.ok, splittable.reason)
        self.assertEqual(sum(splittable.device_bytes), WEIGHTS["upstream"])

    def test_invalid_mode_and_layers(self):
        with self.assertRaises(ValueError):
            place_layers([(1, 8.0)], [1], "magic")
        for empty in ([], [0], [-1], [True]):
            with self.subTest(layers=empty), self.assertRaises(ValueError):
                place_layers([(1, 8.0)], empty)

    def test_drop_largest_multiple(self):
        pool = [(40, 6.0), (20, 14.0)]
        reduced = drop_largest(pool, 3)
        self.assertEqual(reduced, [(40, 6.0), (17, 14.0)])
        self.assertEqual(drop_largest(pool, 60), [])
        with self.assertRaises(ValueError):
            drop_largest(pool, 61)

    def test_estimate_lose_multiple(self):
        e1 = estimate([(40, 6.0), (20, 14.0)], WEIGHTS["upstream"], 10, 1, 1)
        self.assertEqual((e1.usable, e1.after_loss, e1.lost), (520, 506, 14))
        e3 = estimate([(40, 6.0), (20, 14.0)], WEIGHTS["upstream"], 10, 1, 3)
        self.assertEqual((e3.after_loss, e3.lost), (478, 42))
        e_all = estimate([(40, 6.0), (20, 14.0)], WEIGHTS["upstream"], 10, 1, 60)
        self.assertEqual(e_all.after_loss, 0)
        with self.assertRaises(ValueError):
            estimate([(40, 6.0), (20, 14.0)], WEIGHTS["upstream"], 10, 1, 61)
        with self.assertRaises(ValueError):
            estimate([(40, 6.0)], WEIGHTS["upstream"], 0, 1, 1)

    def test_load_layer_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "layers.json"
            good.write_text(json.dumps([3, 4, 5]), encoding="utf-8")
            self.assertEqual(load_layer_bytes(good), [3, 4, 5])
            for bad in ("[]", "[0]", "[-2]", "[1.5]", "[true]", "{}", "nope"):
                path = Path(tmp) / "bad.json"
                path.write_text(bad, encoding="utf-8")
                with self.subTest(bad=bad), self.assertRaises((ValueError, json.JSONDecodeError)):
                    load_layer_bytes(path)


class CapacityCliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ROOT / "tools" / "capacity.py"), *args],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
        )

    def test_default_output_is_unchanged(self):
        proc = self.run_cli("--pool", "40x6", "20x14")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("files=475.25  budget=520.00  margin=+44.75  after_loss=506.00  "
                      "loss_margin=+30.75  ideal_transfer_s>=408", proc.stdout)
        self.assertNotIn("placement[", proc.stdout)

    def test_uniform_placement_cli(self):
        proc = self.run_cli("--pool", "40x6", "20x14", "--layers", "40")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("File-size screen only.", proc.stdout)
        # Mixed pool: only the lightest variant fits contiguously, and only until
        # three 14 GiB devices leave.
        self.assertIn("placement[upstream] contiguous FAIL", proc.stdout)
        self.assertIn("placement[Q2_K_S] contiguous OK", proc.stdout)
        self.assertIn("placement_after_loss[Q2_K_S] contiguous FAIL", proc.stdout)
        uniform = self.run_cli("--pool", "60x14", "--layers", "40")
        self.assertEqual(uniform.returncode, 0, uniform.stderr)
        self.assertIn("placement[upstream] contiguous OK", uniform.stdout)

    def test_json_cli_and_failure_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            layers = Path(tmp) / "layers.json"
            layers.write_text(json.dumps([11 * GIB] * 3), encoding="utf-8")
            proc = self.run_cli("--pool", "4x10", "--layer-bytes", str(layers),
                                "--variant", "upstream", "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            doc = json.loads(proc.stdout)
            upstream = doc["variants"]["upstream"]
            self.assertFalse(upstream["placement"]["ok"])
            self.assertIn("layer 0", upstream["placement"]["reason"])
            self.assertIsNone(doc["variants"]["Q2_K"]["placement"])
        proc = self.run_cli("--pool", "40x12", "--layers", "40", "--json")
        doc = json.loads(proc.stdout)
        self.assertEqual(doc["variants"]["upstream"]["placement"]["ok"], True)

    def test_cli_argument_validation(self):
        bad_layers = self.run_cli("--pool", "4x10", "--layers", "0")
        self.assertNotEqual(bad_layers.returncode, 0)
        too_many = self.run_cli("--pool", "4x10", "--lose-n", "5")
        self.assertNotEqual(too_many.returncode, 0)
        missing_variant = self.run_cli("--pool", "4x10", "--layer-bytes", "nope.json")
        self.assertNotEqual(missing_variant.returncode, 0)


if __name__ == "__main__":
    unittest.main()
