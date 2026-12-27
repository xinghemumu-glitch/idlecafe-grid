import argparse
import tempfile
import unittest
from pathlib import Path

from client.clock import mono
from client.lease import Lease, grant, read_lease, renew_file
from client.stop_signal import StopSignal
from client.trial import SCENARIOS, aggregate, run_trial


class StopSignalTests(unittest.TestCase):
    def test_set_is_set_reset_and_second_handle(self):
        name = f"unit-{mono():.6f}"
        with StopSignal(name) as first, StopSignal(name) as second:
            self.assertFalse(first.is_set())
            self.assertFalse(second.is_set())
            first.set()
            self.assertTrue(first.is_set())
            self.assertTrue(second.is_set())  # a separate handle observes the same event
            second.reset()
            self.assertFalse(first.is_set())
        with StopSignal(name) as fresh:
            self.assertFalse(fresh.is_set())

    def test_sender_close_preserves_pending_stop(self):
        name = f"exit-{mono():.6f}"
        with StopSignal(name) as receiver:
            with StopSignal(name) as sender:
                sender.set()
            self.assertTrue(receiver.is_set())
            receiver.reset()

    def test_invalid_name(self):
        with self.assertRaises(ValueError):
            StopSignal("has space")


class LeaseTests(unittest.TestCase):
    def test_lease_validity_uses_monotonic_time(self):
        lease = Lease("L1", expires_mono=100.0, lease_s=6.0)
        self.assertTrue(lease.valid_at(99.999))
        self.assertFalse(lease.valid_at(100.0))
        self.assertFalse(lease.valid_at(100.001))
        self.assertAlmostEqual(lease.remaining_s(97.0), 3.0)

    def test_grant_and_file_roundtrip(self):
        g = grant("L2", 2.5, now_mono=10.0)
        self.assertEqual((g.expires_mono, g.lease_s), (12.5, 2.5))
        with self.assertRaises(ValueError):
            grant("L2", 0.0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lease.json"
            renewed = renew_file(path, "L3", 1.25, now_mono=50.0)
            loaded = read_lease(path)
            self.assertEqual(loaded, renewed)
            self.assertEqual(loaded.expires_mono, 51.25)
            loaded = read_lease(path)
            assert loaded is not None
            self.assertFalse(loaded.valid_at(52.0))
            path.write_text("not json", encoding="utf-8")
            self.assertIsNone(read_lease(path))
            self.assertIsNone(read_lease(Path(tmp) / "missing.json"))


def make_args(**overrides):
    base = dict(trials=1, lease_s=0.35, renew_interval=0.07, trigger_at=0.15,
                chunk_ms=4.0, buffer_mb=1, max_seconds=5.0)
    base.update(overrides)
    return argparse.Namespace(**base)


class TrialTests(unittest.TestCase):
    def test_every_scenario_stops_without_post_stop_steps(self):
        args = make_args()
        expectations = {
            "customer_arrival": {"stop_signal"},
            "manual_stop": {"stop_signal"},
            "controller_disconnect": {"stop_signal", "lease_expired"},
            "monitor_killed": {"lease_expired"},
            "monitor_absent": {"lease_expired"},
        }
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario):
                trial = run_trial(0, scenario, args)
                self.assertEqual(trial["worker_result"], "stopped")
                self.assertIn(trial["worker_trigger"], expectations[scenario])
                self.assertEqual(trial["chunks_after_stop"], 0)
                self.assertGreater(trial["chunks_submitted"], 0)
                self.assertIsNotNone(trial["stop_from_event_ms"])
                self.assertIsNotNone(trial["release_ms"])
                self.assertGreaterEqual(trial["release_ms"], 0.0)
                self.assertGreaterEqual(trial["stop_from_event_ms"], -0.5)
                if scenario in ("customer_arrival", "manual_stop"):
                    self.assertIsNotNone(trial["detection_ms"])
                    self.assertEqual(trial["monitor_result"], "signaled")
                    self.assertGreaterEqual(trial["detection_ms"], 0.0)
                else:
                    self.assertIsNone(trial["detection_ms"])
                if scenario == "monitor_killed":
                    self.assertEqual(trial["monitor_result"], "killed")
                if scenario == "monitor_absent":
                    self.assertEqual(trial["monitor_result"], "absent")
                if scenario == "controller_disconnect":
                    self.assertIsNotNone(trial["monitor_detect_ms"])

    def test_aggregate_marks_gpu_unverified(self):
        args = make_args()
        trials = [run_trial(0, "monitor_absent", args), run_trial(1, "monitor_absent", args)]
        report = aggregate(trials, "monitor_absent", args)
        self.assertFalse(report["gpu_verified"])
        self.assertTrue(report["checks"]["all_workers_stopped"])
        self.assertEqual(report["checks"]["chunks_after_stop_total"], 0)
        self.assertEqual(report["summary"]["release_ms"]["n"], 2)
        self.assertIn("CPU synthetic buffer only", report["note"])
        self.assertEqual(report["summary"]["detection_ms"]["n"], 0)


if __name__ == "__main__":
    unittest.main()
