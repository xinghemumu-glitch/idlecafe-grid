"""Offline platform simulator for IdleCafe Grid (#8 / #9). No GPU, no network.

It replays a synthetic request trace against fixed model instances and compares
two routing policies:

* ``rr``  - round-robin over healthy compatible instances with a free slot
* ``eft`` - earliest estimated finish time (fastest valid instance first)

The model is deliberately simple: each attempt occupies one slot for
``ttft + input_tokens * prefill + max_output / speed``.  It exercises request
lifecycle rules from docs/architecture.md: whole-request routing only, no
silent model swap, at most one retry when nothing has been emitted yet,
explicit interruption once output has started, stale-epoch rejection, and an
idempotent simulated ledger.  Numbers are simulated, not measured.
"""

import argparse
import heapq
import json
import math
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.stats import fmt, summarize  # noqa: E402

POLICIES = ("rr", "eft")
TERMINAL_STATUSES = ("SUCCESS", "INTERRUPTED", "FAILED", "CANCELLED", "REJECTED")


@dataclass
class Instance:
    id: str
    store: str
    revision: str
    variant: str
    context_limit: int
    slots: int
    speed_tps: float
    ttft_ms: float
    prefill_ms_per_token: float
    healthy: bool = True
    epoch: int = 1
    slot_free: list[float] = field(default_factory=list)
    faults: int = 0

    def est_total(self, req: "Request") -> float:
        return (self.ttft_ms + self.prefill_ms_per_token * req.input_tokens
                + req.output_tokens * 1000.0 / self.speed_tps)


@dataclass
class Attempt:
    index: int
    instance_id: str
    epoch: int
    start: float
    complete_at: float
    ttft: float
    emitted_tokens: int = 0
    state: str = "running"


@dataclass
class Request:
    request_id: str
    client: str
    arrival: float
    input_tokens: int
    output_tokens: int
    deadline_ms: float
    variant: str
    revision: str
    tool_side_effect: bool = False
    status: str = "PENDING"
    reason: str = ""
    attempts: list[Attempt] = field(default_factory=list)
    current: int = 0
    queue_ms: float | None = None
    ttft_ms: float | None = None
    completion_ms: float | None = None
    billed_tokens: int = 0


class Simulator:
    def __init__(self, scenario: dict[str, Any], policy: str = "rr") -> None:
        if policy not in POLICIES:
            raise ValueError(f"policy must be one of {POLICIES}")
        self.scenario = scenario
        self.policy = policy
        self.instances: dict[str, Instance] = {}
        for raw in scenario["instances"]:
            inst = Instance(
                id=raw["id"], store=raw.get("store", ""), revision=raw["revision"],
                variant=raw["variant"], context_limit=int(raw["context_limit"]),
                slots=int(raw.get("slots", 1)), speed_tps=float(raw["speed_tps"]),
                ttft_ms=float(raw["ttft_ms"]),
                prefill_ms_per_token=float(raw["prefill_ms_per_token"]),
                healthy=bool(raw.get("healthy", True)), epoch=int(raw.get("epoch", 1)),
            )
            if inst.id in self.instances:
                raise ValueError(f"duplicate instance id {inst.id}")
            if inst.slots < 1 or inst.speed_tps <= 0 or inst.context_limit < 1:
                raise ValueError(f"instance {inst.id} has invalid capacity or speed")
            inst.slot_free = [0.0] * inst.slots
            self.instances[inst.id] = inst
        if not self.instances:
            raise ValueError("scenario needs at least one instance")

        self.model_revision = scenario.get("model", {}).get("revision")
        self.requests: dict[str, Request] = {}
        self.pending: list[str] = []
        self.ledger: list[dict[str, Any]] = []
        self.heap: list[tuple[float, int, str, dict[str, Any]]] = []
        self.seq = 0
        self.now = 0.0
        self.last_time = 0.0
        self.counters: Counter[str] = Counter()
        self.rr_cursor = 0
        self.rate_limit = scenario.get("rate_limit")
        self.buckets: dict[str, tuple[float, float]] = {}
        self.fault_recovery_ms: list[float] = []

        for raw in scenario.get("requests", []):
            self._push(float(raw["arrival_ms"]), "arrival", raw)
        for raw in scenario.get("duplicate_submissions", []):
            self._push(float(raw["at_ms"]), "dup_submission", raw)
        for raw in scenario.get("faults", []):
            self._push(float(raw["at_ms"]), "fault", raw)
            if raw.get("instance") not in self.instances:
                raise ValueError(f"fault references unknown instance {raw.get('instance')}")
        for raw in scenario.get("cancels", []):
            self._push(float(raw["at_ms"]), "cancel", raw)
        for raw in scenario.get("duplicate_callbacks", []):
            self._push(float(raw["at_ms"]), "dup_callback", raw)

    # ------------------------------------------------------------------ plumbing
    def _push(self, time: float, kind: str, payload: dict[str, Any]) -> None:
        self.seq += 1
        heapq.heappush(self.heap, (time, self.seq, kind, payload))

    def _terminal(self, req: Request, status: str, reason: str, now: float) -> None:
        req.status = status
        req.reason = reason
        if req.completion_ms is None:
            req.completion_ms = now

    def _rate_ok(self, client: str, now: float) -> bool:
        if not self.rate_limit:
            return True
        rate = float(self.rate_limit["per_second"])
        burst = float(self.rate_limit["burst"])
        tokens, last = self.buckets.get(client, (burst, now))
        tokens = min(burst, tokens + max(0.0, now - last) * rate / 1000.0)
        if tokens < 1.0:
            self.buckets[client] = (tokens, now)
            return False
        self.buckets[client] = (tokens - 1.0, now)
        return True

    def _make_request(self, raw: dict[str, Any], now: float) -> Request:
        return Request(
            request_id=str(raw["request_id"]), client=str(raw.get("client", "c1")),
            arrival=float(raw.get("arrival_ms", now)), input_tokens=int(raw["input_tokens"]),
            output_tokens=int(raw["max_output"]), deadline_ms=float(raw["deadline_ms"]),
            variant=str(raw["variant"]),
            revision=str(raw.get("revision", self.model_revision)),
            tool_side_effect=bool(raw.get("tool_side_effect", False)),
        )

    # ------------------------------------------------------------------ events
    def _on_arrival(self, raw: dict[str, Any]) -> None:
        rid = str(raw["request_id"])
        if rid in self.requests:
            self.counters["duplicate_submissions_ignored"] += 1
            return
        req = self._make_request(raw, self.now)
        self.requests[rid] = req
        if not self._rate_ok(req.client, self.now):
            self._terminal(req, "REJECTED", "rate_limited", self.now)
            self.counters["rate_limited"] += 1
            return
        self.pending.append(rid)

    def _on_dup_submission(self, raw: dict[str, Any]) -> None:
        rid = str(raw["request_id"])
        if rid in self.requests:
            self.counters["duplicate_submissions_ignored"] += 1
        else:
            self._on_arrival(raw)

    def _on_complete(self, payload: dict[str, Any]) -> None:
        req = self.requests[payload["request_id"]]
        att = req.attempts[payload["attempt"] - 1]
        if att.state != "running":
            return  # already aborted or declared stale; the late-result path counts it
        inst = self.instances[att.instance_id]
        if not inst.healthy or inst.epoch != att.epoch:
            att.state = "stale"
            self.counters["stale_results_rejected"] += 1
            return
        if req.status != "RUNNING" or req.current != att.index:
            att.state = "ignored"
            self.counters["late_results_ignored"] += 1
            return
        att.state = "success"
        att.emitted_tokens = req.output_tokens
        req.status = "SUCCESS"
        req.reason = "completed"
        req.ttft_ms = att.ttft
        req.completion_ms = self.now
        req.billed_tokens = req.output_tokens
        self.ledger.append({
            "request_id": req.request_id, "attempt": att.index,
            "instance_id": inst.id, "epoch": att.epoch,
            "billed_tokens": req.output_tokens, "at_ms": self.now,
        })

    def _on_fault(self, raw: dict[str, Any]) -> None:
        inst = self.instances[raw["instance"]]
        if not inst.healthy:
            return
        inst.healthy = False
        inst.faults += 1
        down_ms = float(raw["down_ms"])
        rebuild_ms = float(raw["rebuild_ms"])
        late_ms = float(raw.get("late_ms", 800))
        self.fault_recovery_ms.append(down_ms + rebuild_ms)
        self.counters["faults"] += 1

        for req in list(self.requests.values()):
            if req.status != "RUNNING" or not req.attempts:
                continue
            att = req.attempts[req.current - 1]
            if att.state != "running" or att.instance_id != inst.id:
                continue
            att.state = "aborted"
            emitted = max(0.0, self.now - att.start - att.ttft) * inst.speed_tps / 1000.0
            att.emitted_tokens = int(min(req.output_tokens, math.floor(emitted)))
            # The old worker may still report later; it must be refused by epoch.
            self._push(self.now + late_ms, "late_result",
                       {"request_id": req.request_id, "attempt": att.index})
            if att.emitted_tokens > 0:
                req.ttft_ms = att.ttft
                self._terminal(req, "INTERRUPTED", "interrupted_after_output", self.now)
                self.counters["interrupted"] += 1
            elif req.tool_side_effect:
                self._terminal(req, "INTERRUPTED", "interrupted_side_effect", self.now)
                self.counters["interrupted"] += 1
            elif len(req.attempts) >= 2:
                self._terminal(req, "FAILED", "retry_exhausted", self.now)
            else:
                req.status = "PENDING"
                req.reason = "retry_pending"
                self.pending.append(req.request_id)
                self.counters["retries"] += 1
        self._push(self.now + down_ms + rebuild_ms, "rebuild", {"instance_id": inst.id})

    def _on_rebuild(self, payload: dict[str, Any]) -> None:
        inst = self.instances[payload["instance_id"]]
        inst.healthy = True
        inst.epoch += 1
        inst.slot_free = [self.now] * inst.slots
        self.counters["rebuilds"] += 1

    def _on_cancel(self, raw: dict[str, Any]) -> None:
        req = self.requests.get(str(raw["request_id"]))
        if req is None:
            return
        if req.status in ("PENDING", "RUNNING"):
            req.completion_ms = self.now
            self._terminal(req, "CANCELLED", "client_cancel", self.now)
            self.counters["cancelled"] += 1
        else:
            self.counters["cancel_after_terminal_ignored"] += 1

    def _on_dup_callback(self, raw: dict[str, Any]) -> None:
        req = self.requests.get(str(raw["request_id"]))
        index = int(raw["attempt"])
        settled = (req is not None and 1 <= index <= len(req.attempts)
                   and req.attempts[index - 1].state == "success" and req.status == "SUCCESS")
        if settled:
            self.counters["duplicate_callbacks_ignored"] += 1
        else:
            self.counters["duplicate_callbacks_ignored"] += 1
            self.counters["duplicate_callbacks_unsettled"] += 1
        # Idempotent either way: no state change, no ledger entry.

    def _on_late_result(self, payload: dict[str, Any]) -> None:
        # Any result from an attempt whose epoch is no longer current is stale.
        req = self.requests.get(payload["request_id"])
        att = req.attempts[payload["attempt"] - 1] if req else None
        inst = self.instances.get(att.instance_id) if att else None
        if att is None or inst is None or inst.epoch != att.epoch or att.state != "success":
            self.counters["stale_results_rejected"] += 1
        else:
            self.counters["late_results_ignored"] += 1

    # ------------------------------------------------------------------ dispatch
    def _rr(self, candidates: list[Instance]) -> Instance:
        ids = sorted(self.instances)
        count = len(ids)
        for offset in range(count):
            idx = (self.rr_cursor + offset) % count
            inst = self.instances[ids[idx]]
            if any(inst is c for c in candidates):
                self.rr_cursor = (idx + 1) % count
                return inst
        raise AssertionError("no candidate")

    def _start(self, req: Request, inst: Instance, now: float) -> None:
        index = len(req.attempts) + 1
        ttft = inst.ttft_ms + inst.prefill_ms_per_token * req.input_tokens
        total = inst.est_total(req)
        slot = min(range(len(inst.slot_free)), key=lambda j: inst.slot_free[j])
        inst.slot_free[slot] = now + total
        req.attempts.append(Attempt(index=index, instance_id=inst.id, epoch=inst.epoch,
                                    start=now, complete_at=now + total, ttft=ttft))
        req.current = index
        if req.queue_ms is None:
            req.queue_ms = now - req.arrival
        req.status = "RUNNING"
        req.reason = "running"
        self.counters["attempts_started"] += 1
        self._push(now + total, "complete", {"request_id": req.request_id, "attempt": index})

    def _dispatch(self) -> None:
        now = self.now
        if not self.pending:
            return
        waiting: list[str] = []
        for rid in self.pending:
            req = self.requests[rid]
            if req.status != "PENDING":
                continue
            absolute_deadline = req.arrival + req.deadline_ms
            if now > absolute_deadline:
                self._terminal(req, "REJECTED", "deadline_exceeded", now)
                continue
            needs = req.input_tokens + req.output_tokens

            def matches(inst: Instance) -> bool:
                return (inst.variant == req.variant and inst.revision == req.revision
                        and inst.context_limit >= needs)

            # A retry must go to another instance, never back to the one that failed.
            failed = {a.instance_id for a in req.attempts if a.state == "aborted"}
            viable = [inst for inst in self.instances.values() if matches(inst) and inst.id not in failed]
            if not viable:
                if req.attempts:
                    self._terminal(req, "FAILED", "no_healthy_alternative", now)
                else:
                    self._terminal(req, "REJECTED", "no_compatible_instance", now)
                continue
            candidates = [inst for inst in viable if inst.healthy and min(inst.slot_free) <= now]
            if not candidates:
                waiting.append(rid)
                continue
            if self.policy == "eft":
                inst = min(candidates, key=lambda i: (i.est_total(req), i.id))
            else:
                inst = self._rr(candidates)
            if now + inst.est_total(req) > absolute_deadline:
                self._terminal(req, "REJECTED", "deadline_exceeded", now)
                continue
            self._start(req, inst, now)
        self.pending = waiting

    # ------------------------------------------------------------------ run
    def run(self) -> dict[str, Any]:
        while self.heap:
            time, _, kind, payload = heapq.heappop(self.heap)
            self.now = time
            self.last_time = max(self.last_time, time)
            getattr(self, f"_on_{kind}")(payload)
            self._dispatch()
        return self.report()

    def records(self) -> list[dict[str, Any]]:
        rows = []
        for rid in sorted(self.requests):
            req = self.requests[rid]
            rows.append({
                "request_id": req.request_id, "status": req.status, "reason": req.reason,
                "variant": req.variant, "revision": req.revision,
                "arrival_ms": req.arrival, "completion_ms": req.completion_ms,
                "queue_ms": req.queue_ms, "ttft_ms": req.ttft_ms,
                "billed_tokens": req.billed_tokens, "tool_side_effect": req.tool_side_effect,
                "attempts": [{"attempt": a.index, "instance_id": a.instance_id, "epoch": a.epoch,
                              "start_ms": a.start, "complete_at_ms": a.complete_at,
                              "state": a.state, "emitted_tokens": a.emitted_tokens}
                             for a in req.attempts],
            })
        return rows

    def report(self) -> dict[str, Any]:
        records = self.records()
        total = len(records)
        status = Counter(row["status"] for row in records)
        reasons = Counter(row["reason"] for row in records)
        success = [row for row in records if row["status"] == "SUCCESS"]
        ttfts = [row["ttft_ms"] for row in success if row["ttft_ms"] is not None]
        queues = [row["queue_ms"] for row in records if row["queue_ms"] is not None]
        latencies = [row["completion_ms"] - row["arrival_ms"] for row in success
                     if row["completion_ms"] is not None]
        ledger_tokens = sum(entry["billed_tokens"] for entry in self.ledger)
        ledger_ids = [entry["request_id"] for entry in self.ledger]
        success_tokens = sum(row["billed_tokens"] for row in success)
        double_charge = len(ledger_ids) - len(set(ledger_ids))
        unbilled_success = [row["request_id"] for row in success
                            if row["billed_tokens"] != sum(
                                e["billed_tokens"] for e in self.ledger if e["request_id"] == row["request_id"])]
        non_success_charged = [row["request_id"] for row in records
                               if row["status"] != "SUCCESS" and row["billed_tokens"] != 0]
        model_swap = [row["request_id"] for row in records
                      if any(self.instances[a["instance_id"]].variant != row["variant"]
                             or self.instances[a["instance_id"]].revision != row["revision"]
                             for a in row["attempts"])]
        terminal = all(row["status"] in TERMINAL_STATUSES for row in records)
        makespan = self.last_time
        invariants = {
            "every_request_terminal": terminal,
            "one_terminal_per_request": all(row["status"] in TERMINAL_STATUSES for row in records),
            "double_charge": double_charge,
            "unbilled_success": unbilled_success,
            "non_success_charged": non_success_charged,
            "model_swap": model_swap,
            "ledger_matches_success": (len(self.ledger) == len(success)
                                       and ledger_tokens == success_tokens),
        }
        return {
            "policy": self.policy,
            "simulated": True,
            "requests_total": total,
            "status_counts": {name: status.get(name, 0) for name in TERMINAL_STATUSES},
            "reasons": dict(sorted(reasons.items())),
            "success_rate": (len(success) / total) if total else None,
            "retries": self.counters.get("retries", 0),
            "attempts_started": self.counters.get("attempts_started", 0),
            "interrupted": status.get("INTERRUPTED", 0),
            "cancelled": status.get("CANCELLED", 0),
            "late_results_ignored": self.counters.get("late_results_ignored", 0),
            "cancel_after_terminal_ignored": self.counters.get("cancel_after_terminal_ignored", 0),
            "stale_results_rejected": self.counters.get("stale_results_rejected", 0),
            "duplicate_callbacks_ignored": self.counters.get("duplicate_callbacks_ignored", 0),
            "duplicate_callbacks_unsettled": self.counters.get("duplicate_callbacks_unsettled", 0),
            "duplicate_submissions_ignored": self.counters.get("duplicate_submissions_ignored", 0),
            "rate_limited": self.counters.get("rate_limited", 0),
            "faults": self.counters.get("faults", 0),
            "rebuilds": self.counters.get("rebuilds", 0),
            "fault_recovery_ms": list(self.fault_recovery_ms),
            "queue_ms": summarize(queues),
            "ttft_ms": summarize(ttfts),
            "latency_ms": summarize(latencies),
            "billed_tokens": ledger_tokens,
            "billed_tokens_success_rows": success_tokens,
            "ledger_entries": len(self.ledger),
            "makespan_ms": makespan,
            "simulated_effective_tps": (ledger_tokens / (makespan / 1000.0)) if makespan > 0 else None,
            "invariants": invariants,
            "records": records,
            "ledger": list(self.ledger),
        }


def simulate(scenario: dict[str, Any], policy: str = "rr") -> dict[str, Any]:
    return Simulator(scenario, policy).run()


def _table(results: dict[str, dict[str, Any]]) -> str:
    header = ("| policy | requests | success | interrupted | failed | cancelled | rejected | retries |"
              " avg queue ms | P95 TTFT ms | avg latency ms | TPS | stale rejected | double charge |")
    lines = [header, "|" + "---|" * 14]
    for policy, r in results.items():
        lines.append(
            f"| {policy} | {r['requests_total']} | {r['status_counts']['SUCCESS']} |"
            f" {r['status_counts']['INTERRUPTED']} | {r['status_counts']['FAILED']} |"
            f" {r['status_counts']['CANCELLED']} | {r['status_counts']['REJECTED']} | {r['retries']} |"
            f" {fmt(r['queue_ms']['mean'])} | {fmt(r['ttft_ms']['p95'])} |"
            f" {fmt(r['latency_ms']['mean'])} | {fmt(r['simulated_effective_tps'])} |"
            f" {r['stale_results_rejected']} | {r['invariants']['double_charge']} |"
        )
    return "\n".join(lines)


def _violations(report: dict[str, Any]) -> list[str]:
    inv = report["invariants"]
    bad = []
    if not inv["every_request_terminal"]:
        bad.append("non-terminal request")
    if inv["double_charge"] != 0:
        bad.append("double charge")
    if inv["unbilled_success"]:
        bad.append("unbilled success")
    if inv["non_success_charged"]:
        bad.append("non-success charged")
    if inv["model_swap"]:
        bad.append("model swap")
    if not inv["ledger_matches_success"]:
        bad.append("ledger mismatch")
    return bad


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--policy", choices=(*POLICIES, "compare"), default="compare")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--records-out", type=Path, help="Request records JSONL (single policy only)")
    parser.add_argument("--verbose", action="store_true", help="Print one line per request")
    args = parser.parse_args()

    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    policies = POLICIES if args.policy == "compare" else (args.policy,)
    if args.records_out and len(policies) != 1:
        parser.error("--records-out requires a single --policy")
    results = {policy: simulate(scenario, policy) for policy in policies}

    print(f"SIMULATED ONLY - not measured on real instances. scenario={args.scenario.name}")
    print(_table(results))
    for policy, r in results.items():
        bad = _violations(r)
        print(f"[{policy}] invariants: {'OK' if not bad else 'VIOLATIONS: ' + ', '.join(bad)}; "
              f"reasons={r['reasons']}; fault_recovery_ms={r['fault_recovery_ms']}")
        if args.verbose:
            for row in r["records"]:
                attempts = " -> ".join(f"{a['instance_id']}@{a['epoch']}:{a['state']}"
                                       for a in row["attempts"]) or "-"
                print(f"  {row['request_id']} [{row['variant']}] {row['status']}({row['reason']}) "
                      f"queue={fmt(row['queue_ms'])} billed={row['billed_tokens']} attempts={attempts}")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = results if len(results) > 1 else results[policies[0]]
        args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.records_out:
        args.records_out.parent.mkdir(parents=True, exist_ok=True)
        args.records_out.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in results[policies[0]]["records"]),
            encoding="utf-8")
    if any(_violations(r) for r in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
