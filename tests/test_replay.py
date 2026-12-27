import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.replay import EventError, ReplayEngine, run

ROOT = Path(__file__).resolve().parents[1]


def ev(mono: int, seat: str = "s", **kw) -> dict:
    event = {"ts_ms": mono, "mono_ms": mono, "seat_id": seat}
    event.update(kw)
    return event


def bring_up(engine: ReplayEngine, seat: str = "s", boot: str = "b1", mono: int = 0,
             lease_ms: int = 6000) -> None:
    engine.apply(ev(mono, seat, type="authorize", boot_id=boot, granted=True))
    engine.apply(ev(mono + 1, seat, type="session", boot_id=boot, sequence=1, state="IDLE"))
    engine.apply(ev(mono + 2, seat, type="lease", boot_id=boot, lease_ms=lease_ms))
    engine.apply(ev(mono + 3, seat, type="probe", boot_id=boot, ok=True))
    engine.apply(ev(mono + 4, seat, type="work", boot_id=boot, action="assign"))


class ReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.e = ReplayEngine()
        self.s = self.e.seats

    def test_happy_path_states(self) -> None:
        bring_up(self.e)
        seat = self.e.seats["s"]
        self.assertEqual(seat.state, "BUSY")
        self.assertEqual(seat.stats["transitions"], 4)
        states = [row["to"] for row in self.e.trace]
        self.assertEqual(states, ["ELIGIBLE", "LOADING", "READY", "BUSY"])

    def test_locked_screen_stops_even_without_input_and_needs_recheck(self) -> None:
        bring_up(self.e)
        self.e.apply(ev(10, type="session", boot_id="b1", sequence=2, state="LOCKED"))
        self.assertEqual(self.s["s"].state, "RELEASING")
        self.e.apply(ev(11, type="work", boot_id="b1", action="assign"))
        self.assertEqual(self.s["s"].stats["work_rejected"], 1)
        self.e.apply(ev(12, type="released", boot_id="b1", ok=True))
        self.assertEqual(self.s["s"].state, "BLOCKED")
        # IDLE after a stop does not restore compute; a recheck is mandatory.
        self.e.apply(ev(13, type="session", boot_id="b1", sequence=3, state="IDLE"))
        self.assertEqual(self.s["s"].state, "BLOCKED")
        self.e.apply(ev(14, type="work", boot_id="b1", action="assign"))
        self.assertEqual(self.s["s"].stats["work_rejected"], 2)
        self.e.apply(ev(15, type="recheck", boot_id="b1"))
        self.assertEqual(self.s["s"].state, "ELIGIBLE")
        self.assertEqual(self.s["s"].stats["stop_reasons"], {"session_locked": 1})

    def test_sequence_gap_stops_then_snapshot_resyncs(self) -> None:
        bring_up(self.e)
        self.e.apply(ev(10, type="session", boot_id="b1", sequence=3, state="OCCUPIED"))  # seq 2 missing
        seat = self.s["s"]
        self.assertEqual(seat.state, "RELEASING")
        self.assertTrue(seat.sync_required)
        self.assertEqual(seat.stats["sequence_gaps"], 1)
        self.e.apply(ev(11, type="session", boot_id="b1", sequence=4, state="IDLE"))
        self.assertTrue(seat.sync_required)
        self.assertEqual(seat.stats["ignored"], 1)
        self.e.apply(ev(12, type="work", boot_id="b1", action="assign"))
        self.assertEqual(seat.stats["work_rejected"], 1)
        self.e.apply(ev(13, type="snapshot", boot_id="b1", sequence=9, state="IDLE"))
        self.assertFalse(seat.sync_required)
        self.assertEqual(seat.state, "RELEASING")  # snapshot never skips local release
        self.assertEqual(seat.expected_seq, 10)
        self.e.apply(ev(14, type="released", boot_id="b1", ok=True))
        self.e.apply(ev(15, type="recheck", boot_id="b1"))
        self.assertEqual(seat.state, "ELIGIBLE")

    def test_duplicate_and_stale_snapshot_ignored(self) -> None:
        bring_up(self.e)
        self.e.apply(ev(10, type="session", boot_id="b1", sequence=1, state="OCCUPIED"))
        self.assertEqual(self.s["s"].state, "BUSY")
        self.assertEqual(self.s["s"].stats["duplicates_ignored"], 1)
        self.e.apply(ev(11, type="snapshot", boot_id="b1", sequence=1, state="OCCUPIED"))
        self.assertEqual(self.s["s"].stats["duplicates_ignored"], 2)
        self.assertEqual(self.s["s"].state, "BUSY")

    def test_lease_expiry_uses_monotonic_clock_only(self) -> None:
        bring_up(self.e, mono=10, lease_ms=6000)  # granted at 12, expires at 6012
        self.e.apply(ev(6011, type="clock"))
        self.assertEqual(self.s["s"].state, "BUSY")
        # A wildly different wall-clock value must not matter while mono_ms moves forward.
        self.e.apply({"ts_ms": 9_999_999_999, "mono_ms": 6012, "seat_id": "s", "type": "clock"})
        seat = self.s["s"]
        self.assertEqual(seat.state, "RELEASING")
        self.assertEqual(seat.stats["lease_expired"], 1)
        self.assertIsNone(seat.lease_expires)
        self.e.apply(ev(6013, type="work", boot_id="b1", action="assign"))
        self.assertEqual(seat.stats["work_rejected"], 1)

    def test_lease_renewal_keeps_busy_across_midnight(self) -> None:
        midnight = 1_798_467_600_000  # arbitrary wall-clock instant
        self.e.apply({"ts_ms": midnight - 1000, "mono_ms": 0, "seat_id": "s", "type": "authorize",
                      "boot_id": "b1", "granted": True})
        self.e.apply({"ts_ms": midnight - 900, "mono_ms": 100, "seat_id": "s", "type": "session",
                      "boot_id": "b1", "sequence": 1, "state": "IDLE"})
        self.e.apply(ev(200, type="lease", boot_id="b1", lease_ms=6000))
        self.e.apply(ev(300, type="probe", boot_id="b1", ok=True))
        self.e.apply(ev(400, type="work", boot_id="b1", action="assign"))
        self.e.apply(ev(3000, type="lease", boot_id="b1", lease_ms=6000))
        self.e.apply({"ts_ms": midnight + 1000, "mono_ms": 4000, "seat_id": "s", "type": "clock"})
        self.assertEqual(self.s["s"].state, "BUSY")
        self.e.apply(ev(5000, type="lease", boot_id="b1", lease_ms=6000))
        self.assertEqual(self.s["s"].stats["lease_expired"], 0)

    def test_reboot_resets_authorization_and_ignores_old_boot(self) -> None:
        bring_up(self.e)
        self.e.apply(ev(100, type="session", boot_id="b2", sequence=1, state="IDLE"))
        seat = self.s["s"]
        self.assertEqual(seat.state, "UNKNOWN")
        self.assertFalse(seat.authorized)
        self.assertEqual(seat.boot_id, "b2")
        self.assertEqual(seat.stats["rebooted_active"], 1)
        for i, event in enumerate((
            ev(101, type="session", boot_id="b1", sequence=2, state="IDLE"),
            ev(102, type="authorize", boot_id="b1", granted=True),
            ev(103, type="lease", boot_id="b1", lease_ms=6000),
            ev(104, type="work", boot_id="b2", action="assign"),
            ev(105, type="probe", boot_id="b1", ok=True),
        )):
            self.e.apply(event)
        self.assertEqual(seat.state, "UNKNOWN")
        self.assertEqual(seat.stats["old_boot_ignored"], 4)
        self.assertEqual(seat.stats["work_rejected"], 1)
        self.e.apply(ev(106, type="authorize", boot_id="b2", granted=True))
        self.assertEqual(seat.state, "ELIGIBLE")

    def test_release_failure_quarantines(self) -> None:
        bring_up(self.e)
        self.e.apply(ev(10, type="local_stop", boot_id="b1", reason="customer_arrived"))
        self.assertEqual(self.s["s"].state, "RELEASING")
        self.e.apply(ev(11, type="released", boot_id="b1", ok=False))
        seat = self.s["s"]
        self.assertEqual(seat.state, "BLOCKED")
        self.assertTrue(seat.quarantine)
        self.assertEqual(seat.stats["release_failures"], 1)

    def test_monitor_anomaly_blocks_until_monitor_recovers(self) -> None:
        bring_up(self.e)
        self.e.apply(ev(10, type="monitor", boot_id="b1", ok=False))
        self.assertEqual(self.s["s"].state, "RELEASING")
        self.e.apply(ev(11, type="released", boot_id="b1", ok=True))
        self.e.apply(ev(12, type="recheck", boot_id="b1"))
        self.assertEqual(self.s["s"].state, "UNKNOWN")  # monitor still unhealthy
        self.e.apply(ev(13, type="monitor", boot_id="b1", ok=True))
        self.assertEqual(self.s["s"].state, "ELIGIBLE")

    def test_authorization_revoke_and_probe_failure(self) -> None:
        bring_up(self.e)
        self.e.apply(ev(10, type="authorize", boot_id="b1", granted=False))
        self.assertEqual(self.s["s"].state, "RELEASING")
        self.assertEqual(self.s["s"].stats["stop_reasons"], {"authorization_revoked": 1})
        self.e.apply(ev(11, type="released", boot_id="b1", ok=True))
        self.e.apply(ev(12, type="authorize", boot_id="b1", granted=True))
        self.assertEqual(self.s["s"].state, "BLOCKED")
        self.e.apply(ev(13, type="recheck", boot_id="b1"))
        self.e.apply(ev(14, type="lease", boot_id="b1", lease_ms=6000))
        self.e.apply(ev(15, type="probe", boot_id="b1", ok=False))
        self.assertEqual(self.s["s"].state, "RELEASING")
        self.assertEqual(self.s["s"].stats["stop_reasons"]["probe_failed"], 1)

    def test_seats_are_independent(self) -> None:
        bring_up(self.e, seat="A", boot="bA")
        bring_up(self.e, seat="B", boot="bB", mono=10)
        self.e.apply(ev(20, "A", type="session", boot_id="bA", sequence=2, state="LOCKED"))
        self.assertEqual(self.s["A"].state, "RELEASING")
        self.assertEqual(self.s["B"].state, "BUSY")

    def test_malformed_events_raise(self) -> None:
        with self.assertRaises(EventError):
            self.e.apply(ev(0, type="nonsense"))
        with self.assertRaises(EventError):
            self.e.apply(ev(0, type="session", boot_id="b1", sequence=1, state="SLEEPING"))
        with self.assertRaises(EventError):
            self.e.apply(ev(0, type="lease", boot_id="b1", lease_ms=0))
        self.e.apply(ev(100, type="clock"))
        with self.assertRaises(EventError):
            self.e.apply(ev(99, type="clock"))

    def test_run_helper(self) -> None:
        events = [
            ev(0, type="authorize", boot_id="b1", granted=True),
            ev(1, type="session", boot_id="b1", sequence=1, state="IDLE"),
        ]
        self.assertEqual(run(events).seats["s"].state, "ELIGIBLE")


class ReplayCliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(ROOT / "tools" / "replay.py"), *args],
                              cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)

    def test_overnight_example(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.jsonl"
            summary = Path(tmp) / "summary.json"
            proc = self.run_cli("examples/replay/seat38-overnight.jsonl", "--trace", str(trace),
                                "--summary", str(summary), "--expect", "seat-38=ELIGIBLE")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(summary.read_text(encoding="utf-8"))
            stats = data["seats"]["seat-38"]["stats"]
            self.assertEqual(stats["stop_reasons"], {"session_locked": 1, "sequence_gap": 1,
                                                     "lease_expired": 1})
            self.assertEqual(stats["old_boot_ignored"], 3)
            self.assertEqual(stats["work_rejected"], 3)
            self.assertEqual(stats["rebooted_active"], 1)
            rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(row["action"] == "stop" and row["reason"] == "session_locked" for row in rows))
            self.assertTrue(any(row["action"] == "reboot" for row in rows))

    def test_switch_example_and_expectation_failure(self) -> None:
        proc = self.run_cli("examples/replay/switch-a-to-b.jsonl",
                            "--expect", "seat-07=READY", "--expect", "seat-12=READY")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        bad = self.run_cli("examples/replay/switch-a-to-b.jsonl", "--expect", "seat-07=BUSY")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("expectation failed", bad.stderr)


if __name__ == "__main__":
    unittest.main()
