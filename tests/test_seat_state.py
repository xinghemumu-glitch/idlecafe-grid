import unittest
from datetime import datetime

from tools.seat_state import (Decision, EventType, SCENARIOS, SeatEvent,
                              SeatState, SeatTracker, check_scenarios, ev)


class SeatStateTests(unittest.TestCase):
    def test_event_validation(self):
        with self.assertRaises(ValueError):
            SeatEvent("A", "b1", 0, EventType.LOGIN)
        with self.assertRaises(ValueError):
            SeatEvent("A", "b1", True, EventType.LOGIN)
        with self.assertRaises(ValueError):
            ev("A", "b1", 1, "snapshot")
        with self.assertRaises(ValueError):
            ev("A", "b1", 1, "overnight")
        with self.assertRaises(ValueError):
            ev("A", "b1", 1, "not_an_event")

    def test_unknown_state_and_events_before_boot_are_disabled(self):
        tracker = SeatTracker()
        self.assertFalse(tracker.compute_allowed("A"))
        decision = tracker.apply(ev("A", "b1", 1, "login"))
        self.assertEqual(decision, Decision.FAILED_CLOSED)
        self.assertEqual(tracker.records["A"].state, SeatState.UNKNOWN)
        self.assertFalse(tracker.compute_allowed("A"))

    def test_duplicate_and_out_of_order_are_ignored(self):
        tracker = SeatTracker()
        events = [ev("A", "b1", 1, "reboot"), ev("A", "b1", 2, "authorize"),
                  ev("A", "b1", 3, "released"), ev("A", "b1", 4, "login"),
                  ev("A", "b1", 4, "login"), ev("A", "b1", 2, "released")]
        decisions = tracker.replay(events)
        self.assertEqual([d.value for d in decisions],
                         ["accepted", "accepted", "accepted", "accepted",
                          "ignored_duplicate", "ignored_out_of_order"])
        self.assertEqual(tracker.records["A"].state, SeatState.OCCUPIED)
        self.assertFalse(tracker.compute_allowed("A"))

    def test_sequence_gap_requires_snapshot_to_recover(self):
        tracker = SeatTracker()
        for event in [ev("A", "b1", 1, "reboot"), ev("A", "b1", 2, "authorize"),
                      ev("A", "b1", 3, "released")]:
            tracker.apply(event)
        self.assertTrue(tracker.compute_allowed("A"))

        self.assertEqual(tracker.apply(ev("A", "b1", 9, "login")), Decision.FAILED_CLOSED)
        self.assertEqual(tracker.records["A"].state, SeatState.UNKNOWN)
        self.assertTrue(tracker.records["A"].suspended)
        self.assertFalse(tracker.compute_allowed("A"))

        self.assertEqual(tracker.apply(ev("A", "b1", 4, "released")), Decision.ACCEPTED)
        self.assertEqual(tracker.records["A"].state, SeatState.UNKNOWN)
        self.assertFalse(tracker.compute_allowed("A"))

        self.assertEqual(tracker.apply(ev("A", "b1", 5, "snapshot",
                                          at=datetime(2026, 12, 28, 1),
                                          observed_state="idle")), Decision.ACCEPTED)
        self.assertEqual(tracker.records["A"].state, SeatState.ELIGIBLE)
        self.assertTrue(tracker.compute_allowed("A"))

    def test_snapshot_without_timestamp_cannot_verify_idle(self):
        tracker = SeatTracker()
        tracker.replay([ev("A", "b1", 1, "reboot"), ev("A", "b1", 2, "authorize"),
                        ev("A", "b1", 3, "snapshot", observed_state="idle")])
        self.assertEqual(tracker.records["A"].state, SeatState.UNKNOWN)
        self.assertFalse(tracker.compute_allowed("A"))

    def test_stale_boot_cannot_revive_compute(self):
        tracker = SeatTracker()
        decisions = tracker.replay([
            ev("A", "b1", 1, "reboot"), ev("A", "b1", 2, "authorize"),
            ev("A", "b1", 3, "released"), ev("A", "b2", 1, "reboot"),
            ev("A", "b1", 4, "released"), ev("A", "b2", 2, "authorize"),
            ev("A", "b2", 3, "snapshot", at=datetime(2026, 12, 28, 1),
               observed_state="idle"),
        ])
        self.assertEqual(decisions[4], Decision.IGNORED_STALE_BOOT)
        self.assertTrue(tracker.compute_allowed("A"))

    def test_reboot_with_new_boot_requires_sequence_one(self):
        tracker = SeatTracker()
        tracker.replay([ev("A", "b1", 1, "reboot"), ev("A", "b1", 2, "authorize"),
                        ev("A", "b1", 3, "released")])
        self.assertTrue(tracker.compute_allowed("A"))
        self.assertEqual(tracker.apply(ev("A", "b2", 5, "reboot")), Decision.IGNORED_STALE_BOOT)
        self.assertTrue(tracker.compute_allowed("A"))
        self.assertEqual(tracker.apply(ev("A", "b2", 1, "reboot")), Decision.ACCEPTED)
        self.assertEqual(tracker.records["A"].boot_id, "b2")
        self.assertFalse(tracker.compute_allowed("A"))

    def test_window_fail_closed_without_clock(self):
        tracker = SeatTracker(window=(22, 8))
        tracker.replay([ev("A", "b1", 1, "reboot", at=datetime(2026, 12, 27, 22, 0)),
                        ev("A", "b1", 2, "authorize"),
                        ev("A", "b1", 3, "released", at=datetime(2026, 12, 27, 22, 1))])
        self.assertFalse(tracker.compute_allowed("A"))
        self.assertTrue(tracker.compute_allowed("A", datetime(2026, 12, 27, 23, 0)))
        self.assertTrue(tracker.compute_allowed("A", datetime(2026, 12, 28, 7, 59)))
        self.assertFalse(tracker.compute_allowed("A", datetime(2026, 12, 28, 8, 0)))

    def test_all_synthetic_scenarios_pass(self):
        results = check_scenarios()
        self.assertEqual(len(results), len(SCENARIOS))
        for name, ok, problems in results:
            with self.subTest(scenario=name):
                self.assertTrue(ok, problems)


if __name__ == "__main__":
    unittest.main()
