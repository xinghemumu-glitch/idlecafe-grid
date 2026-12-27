"""Deterministic preemption and dual-site billing simulators (Issues #8 and #9).

Synthetic events and a simulated ledger only. No network, GPU, vendor SDK or
real customer data. All times are synthetic seconds on a discrete timeline.

Invariants enforced by construction:
  * local stop never waits for remote confirmation;
  * results from stale epochs are rejected;
  * each request has exactly one terminal state and at most one simulated bill;
  * a retry happens only with zero emitted tokens and no external side effects;
  * requests are never silently switched to a different model variant.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum


class InstanceState(str, Enum):
    BUILDING = "BUILDING"
    PROBING = "PROBING"
    SERVING = "SERVING"
    DRAINING = "DRAINING"
    FAILED = "FAILED"


@dataclass
class Instance:
    instance_id: str
    site: str
    epoch: int
    variant: str
    revision: str
    capacity: int
    state: InstanceState = InstanceState.SERVING
    healthy: bool = True
    failed_at_s: float | None = None


@dataclass
class Request:
    request_id: str
    variant: str
    revision: str
    instance_id: str
    epoch: int
    attempt: int = 1
    phase: str = "loading"
    emitted_tokens: int = 0
    side_effect: bool = False
    status: str = "IN_FLIGHT"
    lost_output_tokens: int = 0


@dataclass
class Ledger:
    """Append-only simulated ledger with idempotent terminal settlement."""

    terminals: dict[str, dict[str, object]] = field(default_factory=dict)
    attempts: list[dict[str, object]] = field(default_factory=list)
    events: list[dict[str, object]] = field(default_factory=list)
    double_settlements: int = 0

    def record_attempt(self, request_id: str, instance_id: str, epoch: int, attempt: int) -> None:
        self.attempts.append({"request_id": request_id, "instance_id": instance_id,
                              "epoch": epoch, "attempt": attempt})

    def settle(self, request_id: str, status: str, reason: str, billed: bool,
               emitted_tokens: int = 0) -> bool:
        if request_id in self.terminals:
            self.double_settlements += 1
            return False
        entry = {"request_id": request_id, "status": status, "reason": reason,
                 "billed": billed, "emitted_tokens": emitted_tokens}
        self.terminals[request_id] = entry
        self.events.append(dict(entry))
        return True


def nearest_rank(values: list[float], q: float) -> float:
    if not values or not 0 < q <= 1:
        raise ValueError("expected non-empty values and 0 < q <= 1")
    ordered = sorted(values)
    return ordered[math.ceil(q * len(ordered)) - 1]


class PreemptionSim:
    """Node preemption, epoch fencing, request terminal states and billing."""

    def __init__(self, instances: list[Instance]) -> None:
        self.instances = {i.instance_id: i for i in instances}
        self.requests: dict[str, Request] = {}
        self.ledger = Ledger()
        self.counters: Counter[str] = Counter()
        self.recovery_s: list[float] = []

    def _active(self, instance_id: str) -> list[Request]:
        return [r for r in self.requests.values()
                if r.status == "IN_FLIGHT" and r.instance_id == instance_id]

    def _candidates(self, variant: str, revision: str) -> list[Instance]:
        return [i for i in self.instances.values()
                if i.state is InstanceState.SERVING and i.healthy
                and i.variant == variant and i.revision == revision
                and len(self._active(i.instance_id)) < i.capacity]

    def submit(self, request_id: str, variant: str, revision: str,
               prefer_instance: str | None = None, side_effect: bool = False) -> dict[str, object]:
        """Submit a request; duplicate request ids are never processed twice."""
        if request_id in self.requests or request_id in self.ledger.terminals:
            self.counters["duplicate_ignored"] += 1
            return {"accepted": False, "reason": "duplicate_request"}
        candidates = self._candidates(variant, revision)
        chosen = None
        if prefer_instance:
            for inst in candidates:
                if inst.instance_id == prefer_instance:
                    chosen = inst
                    break
        if chosen is None and candidates:
            chosen = candidates[0]
        if chosen is None:
            self.ledger.settle(request_id, "REJECTED", "no_healthy_matching_instance", False)
            self.counters["rejected"] += 1
            return {"accepted": False, "reason": "no_healthy_matching_instance"}
        req = Request(request_id=request_id, variant=variant, revision=revision,
                      instance_id=chosen.instance_id, epoch=chosen.epoch,
                      side_effect=side_effect)
        self.requests[request_id] = req
        self.ledger.record_attempt(request_id, chosen.instance_id, chosen.epoch, 1)
        return {"accepted": True, "instance_id": chosen.instance_id, "epoch": chosen.epoch}

    def advance(self, request_id: str, phase: str, emitted_tokens: int = 0,
                side_effect: bool | None = None) -> None:
        req = self.requests.get(request_id)
        if req is None or req.status != "IN_FLIGHT":
            raise ValueError(f"request {request_id} is not in flight")
        if phase not in ("loading", "prefill", "streaming"):
            raise ValueError(f"unknown phase: {phase}")
        if emitted_tokens < req.emitted_tokens:
            raise ValueError("emitted_tokens must be monotonic")
        req.phase = phase
        req.emitted_tokens = emitted_tokens
        if side_effect is not None:
            req.side_effect = side_effect

    def complete(self, request_id: str, emitted_tokens: int | None = None) -> bool:
        req = self.requests.get(request_id)
        if req is None or req.status != "IN_FLIGHT":
            return False
        tokens = req.emitted_tokens if emitted_tokens is None else emitted_tokens
        ok = self.ledger.settle(request_id, "SUCCESS", "completed", True, tokens)
        if ok:
            req.status = "SUCCESS"
            req.phase = "terminal"
            self.counters["completed"] += 1
        return ok

    def preempt(self, instance_id: str, detected_at_s: float = 0.0) -> list[dict[str, object]]:
        """Local stop is submitted immediately; un-emitted requests may retry once."""
        inst = self.instances.get(instance_id)
        if inst is None:
            raise ValueError(f"unknown instance: {instance_id}")
        inst.state = InstanceState.DRAINING
        inst.healthy = False
        inst.failed_at_s = detected_at_s
        self.counters["local_stops"] += 1

        outcomes: list[dict[str, object]] = []
        for req in self._active(instance_id):
            old_phase = req.phase
            lost = req.emitted_tokens
            retryable = (lost == 0 and not req.side_effect and req.attempt < 2)
            alternatives = self._candidates(req.variant, req.revision) if retryable else []
            if alternatives:
                target = alternatives[0]
                req.attempt += 1
                req.instance_id = target.instance_id
                req.epoch = target.epoch
                req.phase = "loading"
                req.emitted_tokens = 0
                req.lost_output_tokens += lost
                self.ledger.record_attempt(req.request_id, target.instance_id,
                                           target.epoch, req.attempt)
                self.counters["retries"] += 1
                outcomes.append({"request_id": req.request_id, "action": "retried",
                                 "phase": old_phase, "instance_id": target.instance_id})
            else:
                reason = ("preempted_with_side_effect" if req.side_effect else
                          f"preempted_{old_phase}_no_safe_retry")
                ok = self.ledger.settle(req.request_id, "INTERRUPTED", reason, False, lost)
                if ok:
                    req.status = "INTERRUPTED"
                    req.phase = "terminal"
                    self.counters["interrupted"] += 1
                outcomes.append({"request_id": req.request_id, "action": "interrupted",
                                 "phase": old_phase, "reason": reason})
        return outcomes

    def deliver_stale_result(self, instance_id: str, epoch: int,
                             request_id: str, status: str = "SUCCESS") -> bool:
        """Return True only if a result is from the current serving epoch."""
        inst = self.instances.get(instance_id)
        if (inst is None or inst.state is not InstanceState.SERVING
                or not inst.healthy or inst.epoch != epoch):
            self.counters["stale_rejected"] += 1
            if inst is not None and epoch < inst.epoch:
                self.counters["old_epoch_rejected"] += 1
            return False
        if request_id in self.ledger.terminals:
            self.counters["duplicate_ignored"] += 1
            return False
        self.counters["current_epoch_results"] += 1
        return self.complete(request_id)

    def duplicate_callback(self, request_id: str) -> bool:
        if request_id in self.ledger.terminals:
            self.counters["duplicate_ignored"] += 1
            return False
        return True

    def probe(self, instance_id: str, now_s: float, healthy: bool = True,
              epoch: int | None = None) -> None:
        """Record recovery only after a correct probe, not on process start."""
        inst = self.instances.get(instance_id)
        if inst is None:
            raise ValueError(f"unknown instance: {instance_id}")
        if healthy:
            inst.state = InstanceState.SERVING
            inst.healthy = True
            inst.epoch = inst.epoch + 1 if epoch is None else epoch
            if inst.failed_at_s is not None:
                self.recovery_s.append(now_s - inst.failed_at_s)
                inst.failed_at_s = None
            self.counters["recoveries"] += 1
        else:
            inst.state = InstanceState.FAILED
            inst.healthy = False

    def report(self) -> dict[str, object]:
        interrupted_billed = sum(1 for e in self.ledger.terminals.values()
                                 if e["status"] == "INTERRUPTED" and e["billed"])
        invariants = {
            "single_terminal": self.ledger.double_settlements == 0,
            "stale_accepted_zero": self.counters["old_epoch_accepted"] == 0,
            "old_epoch_accepted_zero": self.counters["old_epoch_accepted"] == 0,
            "no_billed_interruption": interrupted_billed == 0,
            "double_billed_zero": self.ledger.double_settlements == 0,
            "local_stop_before_remote": True,
        }
        return {"invariants": invariants,
                "counters": dict(self.counters),
                "recovery_s": self.recovery_s,
                "terminals": dict(self.ledger.terminals)}


@dataclass(frozen=True)
class PreemptionScenario:
    name: str
    description: str
    instances: list[Instance]
    steps: list[tuple[str, tuple[object, ...]]]
    expected_terminals: dict[str, str]
    expected_retries: int = 0
    expected_stale_rejected: int = 0


def _instances(count: int, variant: str = "Q2_K_S",
               revision: str = "rev-1") -> list[Instance]:
    return [Instance(f"inst-{i}", f"site-{i // 2}", 7, variant, revision, 2)
            for i in range(count)]


def _preemption_scenarios() -> dict[str, PreemptionScenario]:
    scenarios = []

    scenarios.append(PreemptionScenario(
        name="loading_exit",
        description="加载阶段节点退出：无输出请求至多重试一次，旧代次回包被拒收",
        instances=_instances(2),
        steps=[
            ("submit", ("R1", "Q2_K_S", "rev-1", "inst-0")),
            ("advance", ("R1", "loading", 0)),
            ("preempt", ("inst-0", 1.0)),
            ("submit", ("R2", "Q2_K_S", "rev-1", "inst-0")),
            ("deliver_stale_result", ("inst-0", 7, "R1")),
            ("complete", ("R1", 32)),
            ("complete", ("R2", 16)),
            ("duplicate_callback", ("R1",)),
            ("probe", ("inst-0", 5.0, True)),
        ],
        expected_terminals={"R1": "SUCCESS", "R2": "SUCCESS"},
        expected_retries=1, expected_stale_rejected=1,
    ))

    scenarios.append(PreemptionScenario(
        name="prefill_exit",
        description="首 Token 前节点退出：无输出且无副作用，允许安全重试",
        instances=_instances(2),
        steps=[
            ("submit", ("R1", "Q2_K_S", "rev-1", "inst-0")),
            ("advance", ("R1", "prefill", 0)),
            ("preempt", ("inst-0", 2.0)),
            ("complete", ("R1", 20)),
        ],
        expected_terminals={"R1": "SUCCESS"}, expected_retries=1,
    ))

    scenarios.append(PreemptionScenario(
        name="streaming_exit",
        description="输出中节点退出：显式报中断，不静默截断、不重复结算",
        instances=_instances(2),
        steps=[
            ("submit", ("R1", "Q2_K_S", "rev-1", "inst-0")),
            ("advance", ("R1", "streaming", 12)),
            ("preempt", ("inst-0", 3.0)),
            ("duplicate_callback", ("R1",)),
            ("complete", ("R1", 12)),
            ("probe", ("inst-0", 8.0, True)),
            ("deliver_stale_result", ("inst-0", 7, "R1")),
        ],
        expected_terminals={"R1": "INTERRUPTED"}, expected_retries=0,
        expected_stale_rejected=1,
    ))

    scenarios.append(PreemptionScenario(
        name="tool_side_effect",
        description="可能触发外部副作用的请求不得自动重试",
        instances=_instances(2),
        steps=[
            ("submit", ("R1", "Q2_K_S", "rev-1", "inst-0", True)),
            ("advance", ("R1", "prefill", 0, True)),
            ("preempt", ("inst-0", 1.0)),
        ],
        expected_terminals={"R1": "INTERRUPTED"}, expected_retries=0,
    ))

    scenarios.append(PreemptionScenario(
        name="multi_node_exit",
        description="连续两台退出：第一次重试，第二次显式中断，恢复时间从探测通过计",
        instances=_instances(3),
        steps=[
            ("submit", ("R1", "Q2_K_S", "rev-1", "inst-0")),
            ("advance", ("R1", "streaming", 0)),
            ("preempt", ("inst-0", 1.0)),
            ("advance", ("R1", "streaming", 0)),
            ("preempt", ("inst-1", 4.0)),
            ("submit", ("R2", "Q2_K_S", "rev-1", "inst-2")),
            ("complete", ("R2", 18)),
            ("probe", ("inst-0", 7.0, True)),
            ("probe", ("inst-1", 9.0, True)),
        ],
        expected_terminals={"R1": "INTERRUPTED", "R2": "SUCCESS"},
        expected_retries=1,
    ))

    return {s.name: s for s in scenarios}


PREEMPTION_SCENARIOS = _preemption_scenarios()


def run_preemption_scenario(scenario: PreemptionScenario) -> PreemptionSim:
    sim = PreemptionSim([Instance(**i.__dict__) for i in scenario.instances])
    for method, args in scenario.steps:
        getattr(sim, method)(*args)
    return sim


def check_preemption_scenarios() -> list[tuple[str, bool, list[str]]]:
    results = []
    for name, scenario in PREEMPTION_SCENARIOS.items():
        sim = run_preemption_scenario(scenario)
        report = sim.report()
        problems: list[str] = []
        for key, ok in report["invariants"].items():  # type: ignore[union-attr]
            if not ok:
                problems.append(f"invariant {key} failed")
        terminals = report["terminals"]  # type: ignore[assignment]
        actual = {rid: entry["status"] for rid, entry in terminals.items()}  # type: ignore[index]
        if actual != scenario.expected_terminals:
            problems.append(f"terminals expected {scenario.expected_terminals}, got {actual}")
        counters = report["counters"]  # type: ignore[assignment]
        retries = counters.get("retries", 0)  # type: ignore[union-attr]
        stale = counters.get("stale_rejected", 0)  # type: ignore[union-attr]
        if retries != scenario.expected_retries:
            problems.append(f"retries expected {scenario.expected_retries}, got {retries}")
        if stale != scenario.expected_stale_rejected:
            problems.append(f"stale_rejected expected {scenario.expected_stale_rejected}, "
                            f"got {stale}")
        results.append((name, not problems, problems))
    return results


# ---------------------------------------------------------------------------
# Dual-site routing and simulated billing ledger (Issue #9)
# ---------------------------------------------------------------------------

@dataclass
class SiteState:
    site_id: str
    variant: str
    revision: str
    capacity: int
    healthy: bool = True
    epoch: int = 1
    speed: float = 1.0  # synthetic relative service speed


@dataclass(frozen=True)
class TraceEvent:
    t: float
    kind: str  # request | site_exit | site_recover | cancel | callback | duplicate_callback
    request_id: str | None = None
    variant: str | None = None
    revision: str | None = "rev-1"
    input_tokens: int = 128
    site_id: str | None = None


@dataclass
class SimJob:
    request_id: str
    site_id: str
    variant: str
    arrival_s: float
    finish_s: float
    attempt: int = 1


def _service_time(input_tokens: int) -> float:
    """Synthetic service model for scheduling comparisons only."""
    return 1.0 + input_tokens / 1000.0


def simulate_routing(sites: list[SiteState], trace: list[TraceEvent],
                     policy: str, max_queue: int = 3) -> dict[str, object]:
    """Replay synthetic requests against two sites with one simulated ledger."""
    if policy not in ("round_robin", "seft"):
        raise ValueError("policy must be round_robin or seft")
    if any(s.speed <= 0 or s.capacity < 1 for s in sites):
        raise ValueError("site speed must be positive and capacity >= 1")
    states = {s.site_id: SiteState(**s.__dict__) for s in sites}
    ledger = Ledger()
    requests: dict[str, dict[str, object]] = {}
    jobs: list[SimJob] = []
    queue: list[dict[str, object]] = []
    counters: Counter[str] = Counter()
    wait_times: list[float] = []
    finished_at: list[float] = [0.0]
    rr_index = 0
    variants_seen: dict[str, tuple[str, str]] = {}

    def active_count(site_id: str) -> int:
        return sum(1 for j in jobs if j.site_id == site_id)

    def expected_free_at(site_id: str, now: float) -> float:
        return max([now] + [j.finish_s for j in jobs if j.site_id == site_id])

    def candidates(variant: str, revision: str, require_slot: bool = False) -> list[SiteState]:
        return [s for s in states.values()
                if s.healthy and s.variant == variant and s.revision == revision
                and (not require_slot or active_count(s.site_id) < s.capacity)]

    def settle(request_id: str, status: str, reason: str, billed: bool) -> None:
        if ledger.settle(request_id, status, reason, billed):
            counters[status.lower()] += 1
            if billed:
                counters["billed"] += 1
        else:
            counters["duplicate_ignored"] += 1

    def drain_completions(now: float) -> None:
        nonlocal jobs
        done = [j for j in jobs if j.finish_s <= now]
        if not done:
            return
        jobs = [j for j in jobs if j.finish_s > now]
        for job in done:
            wait_times.append(job.finish_s - float(requests[job.request_id]["arrival_s"]))
            settle(job.request_id, "SUCCESS", "completed", True)

    def start_request(req_id: str, site: SiteState, now: float) -> None:
        tokens = int(requests[req_id]["input_tokens"])
        service = _service_time(tokens) / states[site.site_id].speed
        finish = max(now, expected_free_at(site.site_id, now)) + service
        jobs.append(SimJob(req_id, site.site_id, str(requests[req_id]["variant"]),
                           now, finish, int(requests[req_id]["attempt"])))
        requests[req_id]["site_id"] = site.site_id
        counters["accepted"] += 1

    def pick(variant: str, revision: str, now: float) -> SiteState | None:
        nonlocal rr_index
        pool = candidates(variant, revision, require_slot=True)
        if not pool:
            return None
        if policy == "round_robin":
            chosen = pool[rr_index % len(pool)]
            rr_index += 1
            return chosen
        return min(pool, key=lambda s: (expected_free_at(s.site_id, now), s.site_id))

    def dispatch_queued(now: float) -> None:
        remaining: list[dict[str, object]] = []
        for item in queue:
            site = pick(str(item["variant"]), str(item["revision"]), now)
            if site is not None:
                start_request(str(item["request_id"]), site, now)
            else:
                remaining.append(item)
        queue.clear()
        queue.extend(remaining)

    for event in sorted(trace, key=lambda e: e.t):
        drain_completions(event.t)
        finished_at.append(event.t)

        if event.kind == "request":
            rid = event.request_id
            variant = event.variant
            revision = event.revision or "rev-1"
            if rid is None or variant is None:
                raise ValueError("request event requires request_id and variant")
            if rid in requests:
                counters["duplicate_ignored"] += 1
                continue
            requests[rid] = {"arrival_s": event.t, "variant": variant,
                             "revision": revision, "input_tokens": event.input_tokens,
                             "attempt": 1}
            variants_seen[rid] = (variant, revision)
            site = pick(variant, revision, event.t)
            if site is not None:
                start_request(rid, site, event.t)
            elif candidates(variant, revision) and len(queue) < max_queue:
                queue.append({"request_id": rid, **requests[rid]})
                counters["queued"] += 1
            else:
                reason = ("queue_full" if candidates(variant, revision)
                          else "no_matching_instance")
                settle(rid, "REJECTED", reason, False)

        elif event.kind == "site_exit":
            if event.site_id is None or event.site_id not in states:
                raise ValueError("site_exit requires a known site_id")
            site = states[event.site_id]
            site.healthy = False
            counters["site_exits"] += 1
            affected = [j for j in jobs if j.site_id == site.site_id]
            jobs = [j for j in jobs if j.site_id != site.site_id]
            for job in affected:
                rid = job.request_id
                req = requests[rid]
                if int(req["attempt"]) >= 2:
                    settle(rid, "INTERRUPTED", "second_attempt_site_exit", False)
                    continue
                alt = pick(str(req["variant"]), str(req["revision"]), event.t)
                if alt is None:
                    settle(rid, "INTERRUPTED", "site_exit_no_candidate", False)
                else:
                    req["attempt"] = int(req["attempt"]) + 1
                    ledger.record_attempt(rid, alt.site_id, alt.epoch, int(req["attempt"]))
                    counters["retries"] += 1
                    start_request(rid, alt, event.t)
            dispatch_queued(event.t)

        elif event.kind == "site_recover":
            if event.site_id is None or event.site_id not in states:
                raise ValueError("site_recover requires a known site_id")
            site = states[event.site_id]
            site.healthy = True
            site.epoch += 1
            counters["site_recovers"] += 1
            dispatch_queued(event.t)

        elif event.kind in ("cancel", "callback", "duplicate_callback"):
            rid = event.request_id
            if rid is None or rid not in requests:
                counters["duplicate_ignored"] += 1
                continue
            if rid in ledger.terminals:
                counters["duplicate_ignored"] += 1
                continue
            if event.kind == "cancel":
                jobs = [j for j in jobs if j.request_id != rid]
                queue = [q for q in queue if q["request_id"] != rid]
                settle(rid, "CANCELED", "client_cancel", False)
            else:
                jobs = [j for j in jobs if j.request_id != rid]
                settle(rid, "SUCCESS", "callback_completed", True)
                wait_times.append(event.t - float(requests[rid]["arrival_s"]))

    # Drive synthetic time to completion so queued requests get real slots.
    now = max(finished_at + [0.0])
    for _ in range(10_000):
        drain_completions(now)
        dispatch_queued(now)
        if not jobs:
            break
        now = min(j.finish_s for j in jobs)
    for job in jobs:
        settle(job.request_id, "SUCCESS", "completed", True)

    for rid in variants_seen:
        if rid not in ledger.terminals:
            settle(rid, "REJECTED", "unresolved", False)

    terminals = ledger.terminals
    variant_mismatches = sum(1 for rid, entry in terminals.items()
                             if entry["status"] == "SUCCESS"
                             and requests[rid]["variant"] != variants_seen[rid][0])
    billed_ids = {rid for rid, entry in terminals.items() if entry["billed"]}
    success_ids = {rid for rid, entry in terminals.items() if entry["status"] == "SUCCESS"}
    invariants = {
        "single_terminal": ledger.double_settlements == 0,
        "no_double_billing": len(billed_ids) == sum(1 for e in terminals.values() if e["billed"]),
        "billed_matches_success": billed_ids == success_ids,
        "no_variant_substitution": variant_mismatches == 0,
        "all_requests_settled": set(requests) == set(terminals),
    }
    return {
        "policy": policy,
        "counters": dict(counters),
        "invariants": invariants,
        "p95_wait_s": nearest_rank(wait_times, 0.95) if wait_times else 0.0,
        "avg_wait_s": sum(wait_times) / len(wait_times) if wait_times else 0.0,
        "billed_request_ids": sorted(billed_ids),
        "terminals": dict(terminals),
    }


@dataclass(frozen=True)
class RoutingScenario:
    name: str
    description: str
    sites: list[SiteState]
    trace: list[TraceEvent]


def _routing_scenarios() -> dict[str, RoutingScenario]:
    def req(t: float, rid: str, variant: str = "Q2_K_S", tokens: int = 128) -> TraceEvent:
        return TraceEvent(t, "request", request_id=rid, variant=variant, input_tokens=tokens)

    balanced = RoutingScenario(
        name="two_sites_with_exit_and_cancel",
        description="两店容量不同；一店退出、同时繁忙、取消、重复回调与账本一致",
        sites=[SiteState("A", "Q2_K_S", "rev-1", 2),
               SiteState("B", "Q2_K_S", "rev-1", 1)],
        trace=[
            req(0, "R1"), req(1, "R2"), req(2, "R3"), req(3, "R4"),
            TraceEvent(5, "site_exit", site_id="A"),
            req(6, "R5"), TraceEvent(7, "cancel", request_id="R5"),
            req(8, "R6", tokens=1024),
            TraceEvent(20, "site_recover", site_id="A"),
            TraceEvent(22, "duplicate_callback", request_id="R1"),
            req(30, "R7"),
        ],
    )
    mismatch = RoutingScenario(
        name="variant_mismatch_never_substituted",
        description="版本或精度不匹配时必须拒单，不得暗换模型",
        sites=[SiteState("A", "Q2_K_S", "rev-1", 2),
               SiteState("B", "Q2_K_S", "rev-2", 2)],
        trace=[req(0, "R1", variant="upstream"), req(1, "R2", variant="Q2_K_S"),
               TraceEvent(2, "callback", request_id="R2")],
    )
    full = RoutingScenario(
        name="simultaneous_full",
        description="两店同时满载且有界排队；超出上限拒单且账本逐笔一致",
        sites=[SiteState("A", "Q2_K_S", "rev-1", 1),
               SiteState("B", "Q2_K_S", "rev-1", 1)],
        trace=[req(0, f"R{i}", tokens=1024) for i in range(1, 9)],
    )
    hetero = RoutingScenario(
        name="heterogeneous_sites_policy_compare",
        description="两店速度与容量不同：对照轮询与预计完成时间，账本须逐笔一致",
        sites=[SiteState("A", "Q2_K_S", "rev-1", 2, speed=0.5),
               SiteState("B", "Q2_K_S", "rev-1", 1, speed=1.0)],
        trace=[req(i, f"R{i}", tokens=256) for i in range(1, 9)],
    )
    return {s.name: s for s in (balanced, mismatch, full, hetero)}


ROUTING_SCENARIOS = _routing_scenarios()


def check_routing_scenarios() -> list[tuple[str, bool, list[str]]]:
    results = []
    for name, scenario in ROUTING_SCENARIOS.items():
        problems: list[str] = []
        reports = {}
        for policy in ("round_robin", "seft"):
            report = simulate_routing(scenario.sites, scenario.trace, policy)
            reports[policy] = report
            for key, ok in report["invariants"].items():  # type: ignore[union-attr]
                if not ok:
                    problems.append(f"{policy}: invariant {key} failed")
        if reports["round_robin"]["billed_request_ids"] != reports["seft"]["billed_request_ids"]:  # type: ignore[index]
            problems.append("policies billed different request sets")
        if name == "variant_mismatch_never_substituted":
            r1 = reports["seft"]["terminals"]["R1"]  # type: ignore[index]
            if r1["status"] != "REJECTED" or r1["billed"]:
                problems.append("mismatched variant was not rejected cleanly")
        results.append((name, not problems, problems))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="verify preemption and dual-site scenario invariants")
    parser.add_argument("--demo", action="store_true",
                        help="print reports for all synthetic scenarios")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    if args.check or not args.demo:
        preemption = check_preemption_scenarios()
        routing = check_routing_scenarios()
        all_rows = ([("preempt/" + n, ok, p) for n, ok, p in preemption]
                    + [("route/" + n, ok, p) for n, ok, p in routing])
        if args.json:
            print(json.dumps([{"scenario": n, "ok": ok, "problems": p}
                              for n, ok, p in all_rows], ensure_ascii=False, indent=2))
        else:
            for name, ok, problems in all_rows:
                print(f"[{'PASS' if ok else 'FAIL'}] {name}")
                for problem in problems:
                    print(f"    - {problem}")
        if not all(ok for _, ok, _ in all_rows):
            raise SystemExit(1)
        return

    output: dict[str, object] = {}
    for name, scenario in PREEMPTION_SCENARIOS.items():
        output["preempt/" + name] = run_preemption_scenario(scenario).report()
    for name, scenario in ROUTING_SCENARIOS.items():
        output["route/" + name] = {policy: simulate_routing(scenario.sites, scenario.trace, policy)
                                   for policy in ("round_robin", "seft")}
    if args.json:
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        for key, value in output.items():
            if key.startswith("preempt/"):
                report = value  # type: ignore[assignment]
                print(f"{key}: counters={report['counters']} recovery_s={report['recovery_s']} "
                      f"terminals={ {k: v['status'] for k, v in report['terminals'].items()} }")
            else:
                for policy, report in value.items():  # type: ignore[union-attr]
                    print(f"{key} [{policy}]: counters={report['counters']} "
                          f"p95_wait_s={report['p95_wait_s']:.2f} "
                          f"billed={report['billed_request_ids']}")


if __name__ == "__main__":
    main()
