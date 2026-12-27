import unittest
from economics import calculate
from scheduler import Scheduler


class EconomicsTests(unittest.TestCase):
    def test_cases(self):
        for scenario, profit in [("conservative", -3025), ("base", -1271), ("optimistic", 5144)]:
            self.assertEqual(round(calculate(scenario)["gpu_profit"]), profit)

    def test_tokens(self):
        r = calculate()
        self.assertAlmostEqual(r["token_gross"], 54.432)
        self.assertAlmostEqual(r["break_even_tps"], 3046.441, places=3)
        self.assertEqual(r["max_instance_hours"], 126)

    def test_fragmentation(self):
        self.assertEqual(calculate(nodes=39)["max_instance_hours"], 0)
        self.assertEqual(calculate(utilization=1)["max_instance_hours"], 240)
        self.assertIsNone(calculate(utilization=0)["break_even_price"])
        self.assertIsNone(calculate(platform_fee_rate=1)["break_even_tps"])

    def test_limits(self):
        for kw in [dict(utilization=2), dict(nodes=0), dict(price_per_gpu_hour=float("nan"))]:
            with self.assertRaises(ValueError):
                calculate(**kw)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.s = s = Scheduler()
        s.heartbeat("41", 0, "idle", 12)
        s.heartbeat("38", 0, "idle", 6)
        s.submit("r", 4)
        self.assertEqual(s.dispatch(0), [("38", "r", 1)])

    def test_preempt(self):
        s = self.s
        s.heartbeat("38", 1, "customer")
        self.assertEqual(s.nodes["38"].state, "YIELDING")
        s.released("38")
        self.assertEqual(s.nodes["38"].state, "CUSTOMER")
        self.assertEqual(s.dispatch(2), [("41", "r", 2)])
        self.assertFalse(s.complete("38", "r", 1, 3))
        self.assertTrue(s.complete("41", "r", 2, 3))
        self.assertFalse(s.complete("41", "r", 2, 3))

    def test_stream(self):
        s = self.s
        s.event("38", "r", 1, "output", 1)
        s.heartbeat("38", 2, "customer")
        self.assertEqual(s.requests["r"].status, "interrupted")
        self.assertFalse(s.queue)

    def test_timeout(self):
        s = self.s
        self.assertFalse(s.complete("38", "r", 1, 6))
        self.assertEqual(s.nodes["38"].state, "OFFLINE")
        s.heartbeat("38", 7, "idle", 6)
        self.assertFalse(s.dispatch(7))
        s.released("38")
        s.heartbeat("38", 8, "idle", 6)
        self.assertEqual(s.dispatch(8), [("38", "r", 2)])
        s.event("38", "r", 2, "failure", 9)
        self.assertEqual(s.reports[-1].status, "failed")

    def test_stop(self):
        s = self.s
        s.stop("38")
        s.released("38")
        s.heartbeat("38", 1, "idle", 6)
        self.assertEqual(s.nodes["38"].state, "STOPPED")
        s.resume("38")
        self.assertEqual(s.nodes["38"].state, "UNKNOWN")

    def test_unknown(self):
        s = self.s
        s.heartbeat("38", 1, "customer", healthy=False)
        self.assertEqual(s.reports[-1].reason, "monitor")
        s.released("38")
        s.heartbeat("38", 2, "locked")
        self.assertEqual(s.nodes["38"].state, "UNKNOWN")
        with self.assertRaises(ValueError):
            s.submit("r", 1)
        with self.assertRaises(ValueError):
            s.tick(1)
