import unittest

from tools.protocol_sim import (Instance, InstanceState, Ledger, PREEMPTION_SCENARIOS,
                                PreemptionSim, ROUTING_SCENARIOS, SiteState, TraceEvent,
                                check_preemption_scenarios, check_routing_scenarios,
                                run_preemption_scenario, simulate_routing)


def _sim() -> PreemptionSim:
    return PreemptionSim([
        Instance("inst-0", "site-a", 7, "Q2_K_S", "rev-1", 2),
        Instance("inst-1", "site-b", 7, "Q2_K_S", "rev-1", 2),
    ])


class ProtocolSimTests(unittest.TestCase):
    def test_ledger_is_idempotent(self):
        ledger = Ledger()
        self.assertTrue(ledger.settle("R1", "SUCCESS", "completed", True, 10))
        self.assertFalse(ledger.settle("R1", "SUCCESS", "completed", True, 10))
        self.assertEqual(ledger.double_settlements, 1)
        self.assertEqual(len(ledger.terminals), 1)

    def test_duplicate_request_and_callback_never_double_bill(self):
        sim = _sim()
        sim.submit("R1", "Q2_K_S", "rev-1")
        sim.complete("R1", 20)
        decision = sim.submit("R1", "Q2_K_S", "rev-1")
        self.assertFalse(decision["accepted"])
        self.assertFalse(sim.duplicate_callback("R1"))
        self.assertEqual(sim.counters["duplicate_ignored"], 2)
        self.assertEqual(sum(1 for e in sim.ledger.terminals.values() if e["billed"]), 1)

    def test_safe_retry_once_then_explicit_interrupt(self):
        sim = _sim()
        sim.submit("R1", "Q2_K_S", "rev-1", "inst-0")
        sim.advance("R1", "prefill", 0)
        sim.preempt("inst-0", 1.0)
        self.assertEqual(sim.requests["R1"].instance_id, "inst-1")
        self.assertEqual(sim.requests["R1"].attempt, 2)
        sim.preempt("inst-1", 3.0)
        entry = sim.ledger.terminals["R1"]
        self.assertEqual(entry["status"], "INTERRUPTED")
        self.assertFalse(entry["billed"])
        self.assertEqual(sim.counters["retries"], 1)

    def test_stale_epoch_result_is_rejected(self):
        sim = _sim()
        sim.submit("R1", "Q2_K_S", "rev-1", "inst-0")
        sim.preempt("inst-0", 1.0)
        sim.probe("inst-0", 5.0)
        self.assertEqual(sim.instances["inst-0"].epoch, 8)
        self.assertFalse(sim.deliver_stale_result("inst-0", 7, "R1"))
        self.assertEqual(sim.counters["stale_rejected"], 1)
        self.assertEqual(sim.counters["old_epoch_rejected"], 1)
        self.assertTrue(all(sim.report()["invariants"].values()))

    def test_recovery_measured_from_probe_not_process_start(self):
        sim = _sim()
        sim.preempt("inst-0", 2.0)
        sim.probe("inst-0", 8.5)
        self.assertEqual(sim.recovery_s, [6.5])
        self.assertIs(sim.instances["inst-0"].state, InstanceState.SERVING)

    def test_no_healthy_matching_instance_rejects_without_billing(self):
        sim = PreemptionSim([Instance("a", "s", 1, "Q2_K_S", "rev-1", 1)])
        result = sim.submit("R1", "upstream", "rev-1")
        self.assertFalse(result["accepted"])
        self.assertEqual(sim.ledger.terminals["R1"]["status"], "REJECTED")
        self.assertFalse(sim.ledger.terminals["R1"]["billed"])

    def test_all_preemption_scenarios_pass_invariants(self):
        results = check_preemption_scenarios()
        self.assertEqual(len(results), len(PREEMPTION_SCENARIOS))
        for name, ok, problems in results:
            with self.subTest(scenario=name):
                self.assertTrue(ok, problems)
                report = run_preemption_scenario(PREEMPTION_SCENARIOS[name]).report()
                self.assertTrue(all(report["invariants"].values()), report["invariants"])


class RoutingSimTests(unittest.TestCase):
    def test_policies_keep_identical_billed_set_and_single_terminal(self):
        results = check_routing_scenarios()
        self.assertEqual(len(results), len(ROUTING_SCENARIOS))
        for name, ok, problems in results:
            with self.subTest(scenario=name):
                self.assertTrue(ok, problems)

    def test_cancel_and_duplicate_callback_do_not_bill_twice(self):
        sites = [SiteState("A", "Q2_K_S", "rev-1", 1)]
        trace = [
            TraceEvent(0, "request", request_id="R1", variant="Q2_K_S"),
            TraceEvent(1, "cancel", request_id="R1"),
            TraceEvent(2, "callback", request_id="R1"),
            TraceEvent(3, "duplicate_callback", request_id="R1"),
        ]
        report = simulate_routing(sites, trace, "seft")
        self.assertEqual(report["terminals"]["R1"]["status"], "CANCELED")
        self.assertFalse(report["terminals"]["R1"]["billed"])
        self.assertTrue(all(report["invariants"].values()))
        self.assertEqual(report["counters"]["duplicate_ignored"], 2)

    def test_variant_mismatch_is_rejected(self):
        sites = [SiteState("A", "Q2_K_S", "rev-1", 2)]
        trace = [TraceEvent(0, "request", request_id="R1", variant="upstream")]
        for policy in ("round_robin", "seft"):
            report = simulate_routing(sites, trace, policy)
            self.assertEqual(report["terminals"]["R1"]["reason"], "no_matching_instance")
            self.assertEqual(report["billed_request_ids"], [])


if __name__ == "__main__":
    unittest.main()
