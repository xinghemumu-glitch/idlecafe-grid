import json
import subprocess
import sys
import unittest
from pathlib import Path

from tools.sim import simulate

ROOT = Path(__file__).resolve().parents[1]
REV = "1589ebaad349c28fa53ee02584ff0b48c1728522"


def inst(instance_id="i1", **kw):
    base = {"id": instance_id, "store": "A", "revision": REV, "variant": "Q2_K",
            "context_limit": 2048, "slots": 1, "speed_tps": 10.0, "ttft_ms": 100.0,
            "prefill_ms_per_token": 1.0}
    base.update(kw)
    return base


def req(request_id="r1", arrival_ms=0, **kw):
    base = {"request_id": request_id, "client": "c1", "arrival_ms": arrival_ms,
            "input_tokens": 10, "max_output": 10, "deadline_ms": 60000, "variant": "Q2_K"}
    base.update(kw)
    return base


def scenario(instances=None, requests=None, **kw):
    data = {"model": {"revision": REV},
            "instances": [inst()] if instances is None else instances,
            "requests": [req()] if requests is None else requests}
    data.update(kw)
    return data


class SimTests(unittest.TestCase):
    def test_basic_success_and_single_ledger_entry(self):
        r = simulate(scenario())
        self.assertEqual(r["status_counts"]["SUCCESS"], 1)
        self.assertEqual(r["billed_tokens"], 10)
        self.assertEqual(r["ledger_entries"], 1)
        self.assertEqual(r["ttft_ms"]["p50"], 110.0)
        self.assertEqual(r["records"][0]["queue_ms"], 0.0)
        self.assertEqual(r["records"][0]["completion_ms"], 1110.0)
        self.assertTrue(all(v in (True, 0, []) for v in r["invariants"].values()))

    def test_model_or_revision_mismatch_is_rejected_not_swapped(self):
        for changed in ({"variant": "upstream"}, {"revision": "other-revision"}):
            with self.subTest(changed=changed):
                r = simulate(scenario(requests=[req(**changed)]))
                row = r["records"][0]
                self.assertEqual((row["status"], row["reason"]), ("REJECTED", "no_compatible_instance"))
                self.assertEqual(row["attempts"], [])
                self.assertEqual(r["ledger_entries"], 0)
                self.assertEqual(r["invariants"]["model_swap"], [])

    def test_fault_before_first_token_retries_once_on_another_instance(self):
        s = scenario(instances=[inst("i1"), inst("i2")],
                     faults=[{"at_ms": 50, "instance": "i1", "down_ms": 1000, "rebuild_ms": 500, "late_ms": 100}])
        r = simulate(s, "rr")
        row = r["records"][0]
        self.assertEqual(row["status"], "SUCCESS")
        self.assertEqual([a["instance_id"] for a in row["attempts"]], ["i1", "i2"])
        self.assertEqual(row["attempts"][0]["state"], "aborted")
        self.assertEqual(row["attempts"][0]["emitted_tokens"], 0)
        self.assertEqual(row["attempts"][1]["state"], "success")
        self.assertEqual(r["retries"], 1)
        self.assertEqual(r["stale_results_rejected"], 1)
        self.assertEqual(r["ledger_entries"], 1)
        self.assertEqual(r["billed_tokens"], 10)
        self.assertEqual(r["fault_recovery_ms"], [1500.0])

    def test_fault_after_output_interrupts_without_retry_or_charge(self):
        s = scenario(instances=[inst("i1"), inst("i2")],
                     faults=[{"at_ms": 600, "instance": "i1", "down_ms": 1000, "rebuild_ms": 500, "late_ms": 100}])
        r = simulate(s)
        row = r["records"][0]
        self.assertEqual((row["status"], row["reason"]), ("INTERRUPTED", "interrupted_after_output"))
        self.assertEqual(len(row["attempts"]), 1)
        self.assertGreater(row["attempts"][0]["emitted_tokens"], 0)
        self.assertEqual(r["retries"], 0)
        self.assertEqual(r["ledger_entries"], 0)
        self.assertEqual(row["billed_tokens"], 0)
        self.assertEqual(r["stale_results_rejected"], 1)
        self.assertEqual(r["invariants"]["non_success_charged"], [])

    def test_tool_side_effect_forbids_retry_even_before_output(self):
        s = scenario(instances=[inst("i1"), inst("i2")], requests=[req(tool_side_effect=True)],
                     faults=[{"at_ms": 50, "instance": "i1", "down_ms": 1000, "rebuild_ms": 500}])
        r = simulate(s)
        row = r["records"][0]
        self.assertEqual((row["status"], row["reason"]), ("INTERRUPTED", "interrupted_side_effect"))
        self.assertEqual(len(row["attempts"]), 1)
        self.assertEqual(r["retries"], 0)
        self.assertEqual(r["ledger_entries"], 0)

    def test_second_failure_exhausts_retry(self):
        s = scenario(instances=[inst("i1"), inst("i2")],
                     faults=[{"at_ms": 50, "instance": "i1", "down_ms": 1000, "rebuild_ms": 500},
                             {"at_ms": 150, "instance": "i2", "down_ms": 1000, "rebuild_ms": 500}])
        r = simulate(s)
        row = r["records"][0]
        self.assertEqual((row["status"], row["reason"]), ("FAILED", "retry_exhausted"))
        self.assertEqual([a["state"] for a in row["attempts"]], ["aborted", "aborted"])
        self.assertEqual(r["retries"], 1)
        self.assertEqual(r["ledger_entries"], 0)

    def test_retry_never_returns_to_failed_instance(self):
        s = scenario(instances=[inst("i1", variant="Q2_K"), inst("i2", variant="upstream")],
                     faults=[{"at_ms": 50, "instance": "i1", "down_ms": 1000, "rebuild_ms": 500}])
        r = simulate(s)
        row = r["records"][0]
        self.assertEqual((row["status"], row["reason"]), ("FAILED", "no_healthy_alternative"))
        self.assertTrue(all(a["instance_id"] == "i1" for a in row["attempts"]))
        self.assertEqual(r["invariants"]["model_swap"], [])

    def test_stale_epoch_result_rejected_after_rebuild(self):
        # i1 fails pre-output; i1 rebuilds with epoch 2, yet the old attempt's result arrives later.
        s = scenario(instances=[inst("i1"), inst("i2")],
                     faults=[{"at_ms": 50, "instance": "i1", "down_ms": 100, "rebuild_ms": 50, "late_ms": 2000}])
        r = simulate(s)
        row = r["records"][0]
        self.assertEqual(row["status"], "SUCCESS")
        self.assertEqual(row["attempts"][1]["instance_id"], "i2")
        self.assertEqual(r["stale_results_rejected"], 1)
        self.assertEqual(r["ledger_entries"], 1)
        self.assertEqual(r["invariants"]["double_charge"], 0)

    def test_rebuild_increments_epoch_and_accepts_new_work(self):
        s = scenario(requests=[req("r1", arrival_ms=5000)],
                     faults=[{"at_ms": 1000, "instance": "i1", "down_ms": 500, "rebuild_ms": 500}])
        r = simulate(s)
        row = r["records"][0]
        self.assertEqual(row["status"], "SUCCESS")
        self.assertEqual(row["attempts"][0]["epoch"], 2)
        self.assertEqual(r["rebuilds"], 1)

    def test_duplicate_callbacks_and_submissions_charge_once(self):
        s = scenario(requests=[req("r1", arrival_ms=0)],
                     duplicate_callbacks=[{"at_ms": 1500, "request_id": "r1", "attempt": 1},
                                          {"at_ms": 1600, "request_id": "r1", "attempt": 1}],
                     duplicate_submissions=[{"at_ms": 500, **req("r1", arrival_ms=500)}])
        r = simulate(s)
        self.assertEqual(r["requests_total"], 1)
        self.assertEqual(r["billed_tokens"], 10)
        self.assertEqual(r["ledger_entries"], 1)
        self.assertEqual(r["duplicate_callbacks_ignored"], 2)
        self.assertEqual(r["duplicate_submissions_ignored"], 1)
        self.assertEqual(r["invariants"]["double_charge"], 0)
        self.assertTrue(r["invariants"]["ledger_matches_success"])

    def test_cancel_queued_and_running(self):
        s = scenario(requests=[req("r1", arrival_ms=0), req("r2", arrival_ms=10)],
                     cancels=[{"at_ms": 100, "request_id": "r2"},
                              {"at_ms": 200, "request_id": "r1"},
                              {"at_ms": 300, "request_id": "r1"}])
        r = simulate(s)
        rows = {row["request_id"]: row for row in r["records"]}
        self.assertEqual(rows["r1"]["status"], "CANCELLED")
        self.assertEqual(rows["r2"]["status"], "CANCELLED")
        self.assertEqual(rows["r2"]["attempts"], [])
        self.assertEqual(r["ledger_entries"], 0)
        self.assertEqual(r["cancelled"], 2)
        self.assertEqual(r["status_counts"]["SUCCESS"], 0)

    def test_cancel_after_success_is_ignored(self):
        s = scenario(cancels=[{"at_ms": 2000, "request_id": "r1"}])
        r = simulate(s)
        self.assertEqual(r["records"][0]["status"], "SUCCESS")
        self.assertEqual(r["cancelled"], 0)
        self.assertEqual(r["ledger_entries"], 1)

    def test_deadline_exceeded_rejected_without_charge(self):
        s = scenario(requests=[req("r1", max_output=100, deadline_ms=5000)])
        r = simulate(s)
        row = r["records"][0]
        self.assertEqual((row["status"], row["reason"]), ("REJECTED", "deadline_exceeded"))
        self.assertEqual(row["attempts"], [])
        self.assertEqual(r["ledger_entries"], 0)

    def test_rate_limit_rejects_only_excess_for_that_client(self):
        s = scenario(requests=[req("r1", client="c1", arrival_ms=0), req("r2", client="c1", arrival_ms=10),
                               req("r3", client="c2", arrival_ms=20)],
                     rate_limit={"per_second": 0.01, "burst": 1})
        r = simulate(s)
        rows = {row["request_id"]: row for row in r["records"]}
        self.assertEqual(rows["r1"]["status"], "SUCCESS")
        self.assertEqual((rows["r2"]["status"], rows["r2"]["reason"]), ("REJECTED", "rate_limited"))
        self.assertEqual(rows["r3"]["status"], "SUCCESS")
        self.assertEqual(r["ledger_entries"], 2)

    def test_effective_finish_time_beats_round_robin_on_skewed_speeds(self):
        instances = [inst("slow", speed_tps=2.0), inst("fast", speed_tps=20.0)]
        # Staggered arrivals keep the fast instance free each time, so round-robin
        # still sends every second request to the slow one while EFT does not.
        requests = [req(f"r{i}", arrival_ms=(i - 1) * 2000, max_output=20, deadline_ms=600000)
                    for i in range(1, 7)]
        rr = simulate(scenario(instances=instances, requests=requests), "rr")
        eft = simulate(scenario(instances=instances, requests=requests), "eft")
        self.assertEqual(rr["status_counts"]["SUCCESS"], 6)
        self.assertEqual(eft["status_counts"]["SUCCESS"], 6)
        self.assertLess(eft["latency_ms"]["mean"], rr["latency_ms"]["mean"])
        self.assertGreater(eft["simulated_effective_tps"], rr["simulated_effective_tps"])
        for report in (rr, eft):
            self.assertEqual(report["invariants"]["double_charge"], 0)
            self.assertTrue(report["invariants"]["ledger_matches_success"])

    def test_slots_allow_parallel_requests(self):
        s = scenario(instances=[inst("i1", slots=2)], requests=[req("r1"), req("r2")])
        r = simulate(s)
        self.assertEqual(r["status_counts"]["SUCCESS"], 2)
        self.assertEqual({row["queue_ms"] for row in r["records"]}, {0.0})

    def test_invalid_scenario(self):
        with self.assertRaises(ValueError):
            simulate(scenario(instances=[]))
        with self.assertRaises(ValueError):
            simulate(scenario(faults=[{"at_ms": 1, "instance": "ghost", "down_ms": 1, "rebuild_ms": 1}]))
        with self.assertRaises(ValueError):
            simulate(scenario(), "magic")


class SimCliTests(unittest.TestCase):
    def test_example_compare_runs_clean(self):
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "sim.py"), "--scenario",
                               str(ROOT / "examples" / "sim" / "two_store.json"), "--policy", "compare"],
                              cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SIMULATED ONLY", proc.stdout)
        self.assertIn("| rr |", proc.stdout)
        self.assertIn("| eft |", proc.stdout)
        self.assertIn("invariants: OK", proc.stdout)

    def test_json_output(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            records = Path(tmp) / "records.jsonl"
            proc = subprocess.run([sys.executable, str(ROOT / "tools" / "sim.py"), "--scenario",
                                   str(ROOT / "examples" / "sim" / "two_store.json"), "--policy", "rr",
                                   "--json-out", str(out), "--records-out", str(records)],
                                  cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["policy"], "rr")
            self.assertEqual(data["requests_total"], 20)
            self.assertEqual(len(records.read_text(encoding="utf-8").strip().splitlines()), 20)
            self.assertGreater(data["retries"], 0)
            self.assertGreater(data["stale_results_rejected"], 0)


if __name__ == "__main__":
    unittest.main()
