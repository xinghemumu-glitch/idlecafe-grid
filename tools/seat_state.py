"""Offline, replayable seat state machine for IdleCafe Grid (Issue #4).

Pure standard library, synthetic events only. Never reads billing databases,
vendor APIs, customer identities or site identifiers.

The adapter contract (docs/architecture.md, docs/site.md) is fail-closed:
compute is allowed only when the seat is authorized, verified idle and inside
the configured time window. Unknown state, sequence gaps, disconnects and
stale boot ids always disable compute.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class SeatState(str, Enum):
    UNKNOWN = "UNKNOWN"
    ELIGIBLE = "ELIGIBLE"
    OCCUPIED = "OCCUPIED"
    RELEASING = "RELEASING"
    BLOCKED = "BLOCKED"


class EventType(str, Enum):
    LOGIN = "login"
    SELECT_SEAT = "select_seat"
    LOCK = "lock"
    OVERNIGHT = "overnight"
    LOGOUT = "logout"
    RELEASED = "released"
    REBOOT = "reboot"
    DISCONNECT = "disconnect"
    SNAPSHOT = "snapshot"
    AUTHORIZE = "authorize"
    REVOKE = "revoke"
    MAINTENANCE = "maintenance"
    HEARTBEAT = "heartbeat"


class Decision(str, Enum):
    ACCEPTED = "accepted"
    IGNORED_DUPLICATE = "ignored_duplicate"
    IGNORED_OUT_OF_ORDER = "ignored_out_of_order"
    IGNORED_STALE_BOOT = "ignored_stale_boot"
    FAILED_CLOSED = "failed_closed"


SNAPSHOT_STATES = {"idle": SeatState.ELIGIBLE,
                   "occupied": SeatState.OCCUPIED,
                   "unknown": SeatState.UNKNOWN}
OCCUPIED_EVENTS = {EventType.LOGIN, EventType.SELECT_SEAT,
                   EventType.LOCK, EventType.OVERNIGHT}


@dataclass(frozen=True)
class SeatEvent:
    """One seat-level event with monotonic boot id and sequence."""

    seat_id: str
    boot_id: str
    sequence: int
    kind: EventType
    source: str = "synthetic"
    observed_state: str | None = None
    at: datetime | None = None
    until: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("seat_id", "boot_id", "source"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 1:
            raise ValueError("sequence must be a positive integer")
        if not isinstance(self.kind, EventType):
            raise ValueError(f"unknown event kind: {self.kind!r}")
        if self.kind is EventType.SNAPSHOT and self.observed_state not in SNAPSHOT_STATES:
            raise ValueError("snapshot requires observed_state in idle/occupied/unknown")
        if self.kind is EventType.OVERNIGHT and self.until is None:
            raise ValueError("overnight requires an explicit until timestamp")
        if self.at is not None and not isinstance(self.at, datetime):
            raise ValueError("at must be a datetime or None")
        if self.until is not None and not isinstance(self.until, datetime):
            raise ValueError("until must be a datetime or None")


@dataclass
class SeatRecord:
    seat_id: str
    boot_id: str = ""
    last_sequence: int = 0
    state: SeatState = SeatState.UNKNOWN
    authorized: bool = False
    suspended: bool = False
    reason: str = "initial"
    overnight_until: datetime | None = None


@dataclass(frozen=True)
class ReplayStep:
    event: SeatEvent
    decision: Decision
    state: SeatState
    compute_allowed: bool
    reason: str


@dataclass(frozen=True)
class Checkpoint:
    """Assert compute permission at a given event index and local time."""

    after: int
    now: datetime | None
    expected: dict[str, bool]


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    events: list[SeatEvent]
    window: tuple[int, int] | None = None
    now: datetime | None = None
    expected_states: dict[str, SeatState] = field(default_factory=dict)
    expected_allowed: dict[str, bool] = field(default_factory=dict)
    expected_decisions: dict[str, int] = field(default_factory=dict)
    checkpoints: list[Checkpoint] = field(default_factory=list)


def _in_window(now: datetime, window: tuple[int, int]) -> bool:
    start, end = window
    hour = now.hour
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


class SeatTracker:
    """Replay seat events and decide whether compute is permitted."""

    def __init__(self, window: tuple[int, int] | None = None) -> None:
        if window is not None:
            if (not isinstance(window, tuple) or len(window) != 2
                    or any(not isinstance(h, int) or not 0 <= h <= 24 for h in window)):
                raise ValueError("window must be (start_hour, end_hour) with hours 0..24")
        self.window = window
        self.records: dict[str, SeatRecord] = {}
        self.history: list[ReplayStep] = []

    def _ensure(self, seat_id: str) -> SeatRecord:
        record = self.records.get(seat_id)
        if record is None:
            record = SeatRecord(seat_id=seat_id)
            self.records[seat_id] = record
        return record

    def compute_allowed(self, seat_id: str, now: datetime | None = None) -> bool:
        record = self.records.get(seat_id)
        if record is None:
            return False
        if not record.authorized or record.state is not SeatState.ELIGIBLE or record.suspended:
            return False
        if self.window is not None:
            if now is None:
                return False
            if not _in_window(now, self.window):
                return False
        if record.overnight_until is not None:
            if now is None or now < record.overnight_until:
                return False
        return True

    def _fail_closed(self, record: SeatRecord, reason: str) -> None:
        record.state = SeatState.UNKNOWN
        record.suspended = True
        record.reason = reason

    def apply(self, event: SeatEvent) -> Decision:
        """Apply one event; return how it was handled and append to history."""
        record = self._ensure(event.seat_id)

        # A reboot carries the *new* boot id and resets sequence to 1.
        if event.kind is EventType.REBOOT and event.boot_id != record.boot_id:
            if event.sequence != 1:
                decision = Decision.IGNORED_STALE_BOOT
            else:
                record.boot_id = event.boot_id
                record.last_sequence = 1
                record.state = SeatState.UNKNOWN
                record.authorized = False
                record.suspended = False
                record.reason = "reboot_reverify"
                record.overnight_until = None
                decision = Decision.ACCEPTED
            self._record(event, decision, record)
            return decision

        # First boot-bearing event must register a boot id.
        if not record.boot_id:
            if event.kind in (EventType.REBOOT, EventType.SNAPSHOT):
                record.boot_id = event.boot_id
                record.last_sequence = event.sequence
                record.state = SeatState.UNKNOWN
                record.suspended = False
                record.reason = "boot_registered" if event.kind is EventType.REBOOT else "snapshot"
                if event.kind is EventType.SNAPSHOT:
                    self._apply_snapshot(record, event)
                decision = Decision.ACCEPTED
            else:
                self._fail_closed(record, "no_boot_registered")
                decision = Decision.FAILED_CLOSED
            self._record(event, decision, record)
            return decision

        # Events from another boot never alter state or revive compute.
        if event.boot_id != record.boot_id:
            decision = Decision.IGNORED_STALE_BOOT
            self._record(event, decision, record)
            return decision

        if event.sequence == record.last_sequence:
            decision = Decision.IGNORED_DUPLICATE
            self._record(event, decision, record)
            return decision
        if event.sequence < record.last_sequence:
            decision = Decision.IGNORED_OUT_OF_ORDER
            self._record(event, decision, record)
            return decision
        if event.sequence > record.last_sequence + 1:
            self._fail_closed(record, f"sequence_gap:{record.last_sequence}->{event.sequence}")
            self._record(event, Decision.FAILED_CLOSED, record)
            return Decision.FAILED_CLOSED

        record.last_sequence = event.sequence
        decision = self._dispatch(record, event)
        self._record(event, decision, record)
        return decision

    @staticmethod
    def _apply_snapshot(record: SeatRecord, event: SeatEvent) -> None:
        target = SNAPSHOT_STATES[event.observed_state]  # type: ignore[index]
        record.suspended = False
        record.overnight_until = None
        if target is SeatState.ELIGIBLE and (not record.authorized or event.at is None):
            record.state = SeatState.UNKNOWN
            record.reason = "snapshot_unverified"
        else:
            record.state = target
            record.reason = "snapshot"

    def _dispatch(self, record: SeatRecord, event: SeatEvent) -> Decision:
        kind = event.kind
        if kind in OCCUPIED_EVENTS:
            record.state = SeatState.OCCUPIED
            record.reason = kind.value
            record.overnight_until = event.until if kind is EventType.OVERNIGHT else None
        elif kind is EventType.LOGOUT:
            record.state = SeatState.RELEASING
            record.reason = "logout_awaiting_cleanup"
            record.overnight_until = None
        elif kind is EventType.RELEASED:
            if record.suspended or not record.authorized:
                record.state = SeatState.UNKNOWN
                record.reason = "release_unverified"
            else:
                record.state = SeatState.ELIGIBLE
                record.reason = "released"
        elif kind is EventType.SNAPSHOT:
            self._apply_snapshot(record, event)
        elif kind is EventType.AUTHORIZE:
            record.authorized = True
            record.reason = "authorized"
        elif kind is EventType.REVOKE:
            record.authorized = False
            self._fail_closed(record, "authorization_revoked")
        elif kind is EventType.DISCONNECT:
            self._fail_closed(record, "adapter_disconnected")
        elif kind is EventType.MAINTENANCE:
            self._fail_closed(record, "maintenance")
        elif kind is EventType.REBOOT:
            record.state = SeatState.UNKNOWN
            record.suspended = False
            record.authorized = False
            record.overnight_until = None
            record.reason = "reboot_reverify"
        elif kind is EventType.HEARTBEAT:
            record.reason = "heartbeat"
        return Decision.ACCEPTED

    def _record(self, event: SeatEvent, decision: Decision, record: SeatRecord) -> None:
        self.history.append(ReplayStep(event, decision, record.state,
                                       self.compute_allowed(event.seat_id), record.reason))

    def replay(self, events: list[SeatEvent]) -> list[ReplayStep]:
        return [self.apply(event) for event in events]

    def view(self, now: datetime | None = None) -> dict[str, dict[str, object]]:
        return {
            seat_id: {
                "boot_id": r.boot_id,
                "sequence": r.last_sequence,
                "state": r.state.value,
                "authorized": r.authorized,
                "suspended": r.suspended,
                "reason": r.reason,
                "compute_allowed": self.compute_allowed(seat_id, now),
            }
            for seat_id, r in sorted(self.records.items())
        }


def ev(seat: str, boot: str, seq: int, kind: str, **kwargs: object) -> SeatEvent:
    """Compact constructor for synthetic scenarios."""
    return SeatEvent(seat_id=seat, boot_id=boot, sequence=seq,
                     kind=EventType(kind), **kwargs)  # type: ignore[arg-type]


def _scenarios() -> dict[str, Scenario]:
    t0 = datetime(2026, 12, 27, 22, 10)
    t1 = datetime(2026, 12, 27, 23, 0)
    t2 = datetime(2026, 12, 27, 23, 40)
    t3 = datetime(2026, 12, 27, 23, 55)
    t4 = datetime(2026, 12, 28, 7, 0)
    t5 = datetime(2026, 12, 28, 8, 10)
    t6 = datetime(2026, 12, 28, 8, 20)
    t7 = datetime(2026, 12, 28, 8, 30)

    swap = Scenario(
        name="swap_a_to_b",
        description="A 换 B：B 选座提前退让，A 挂机锁后重启；旧 boot 事件不能恢复算力",
        events=[
            ev("A", "b1", 1, "reboot", at=t0), ev("A", "b1", 2, "authorize", at=t0),
            ev("A", "b1", 3, "released", at=t0),
            ev("B", "b1", 1, "reboot", at=t0), ev("B", "b1", 2, "authorize", at=t0),
            ev("B", "b1", 3, "released", at=t0),
            ev("B", "b1", 4, "select_seat", at=t1),
            ev("A", "b1", 4, "lock", at=t1),
            ev("A", "b2", 1, "reboot", at=t2),
            ev("A", "b1", 5, "released", at=t2),
            ev("B", "b1", 5, "login", at=t2),
            ev("A", "b2", 2, "authorize", at=t2), ev("A", "b2", 3, "released", at=t2),
        ],
        expected_states={"A": SeatState.ELIGIBLE, "B": SeatState.OCCUPIED},
        expected_allowed={"A": True, "B": False},
        expected_decisions={"ignored_stale_boot": 1},
    )

    overnight = Scenario(
        name="lock_overnight_window",
        description="挂机锁与跨日包夜：窗口重开不自动恢复；仅在明确释放后可信空闲",
        window=(22, 8),
        now=t7,
        events=[
            ev("S", "b1", 1, "reboot", at=t0), ev("S", "b1", 2, "authorize", at=t0),
            ev("S", "b1", 3, "released", at=t0),
            ev("S", "b1", 4, "login", at=t1),
            ev("S", "b1", 5, "lock", at=t2),
            ev("S", "b1", 6, "overnight", at=t3, until=t6),
            ev("S", "b1", 7, "logout", at=t5),
            ev("S", "b1", 8, "released", at=t6),
        ],
        checkpoints=[
            Checkpoint(6, t4, {"S": False}),
            Checkpoint(7, t4, {"S": False}),
            Checkpoint(8, datetime(2026, 12, 28, 7, 30), {"S": True}),
            Checkpoint(8, t7, {"S": False}),
        ],
        expected_states={"S": SeatState.ELIGIBLE},
        expected_allowed={"S": False},
    )

    ordering = Scenario(
        name="ordering_and_gap",
        description="重复/乱序事件被忽略；序号缺口先停并需全量快照才能恢复",
        events=[
            ev("N", "b1", 1, "reboot", at=t0), ev("N", "b1", 2, "authorize", at=t0),
            ev("N", "b1", 3, "released", at=t0),
            ev("N", "b1", 4, "login", at=t1),
            ev("N", "b1", 4, "login", at=t1),
            ev("N", "b1", 2, "released", at=t1),
            ev("N", "b1", 7, "released", at=t2),
            ev("N", "b1", 5, "released", at=t2),
            ev("N", "b1", 6, "snapshot", at=t2, observed_state="idle"),
        ],
        expected_states={"N": SeatState.ELIGIBLE},
        expected_allowed={"N": True},
        expected_decisions={"ignored_duplicate": 1, "ignored_out_of_order": 1,
                            "failed_closed": 1},
    )

    disconnect = Scenario(
        name="disconnect_and_reboot",
        description="接口失联与重启：未知状态禁用，重启后旧事件无法恢复算力",
        events=[
            ev("D", "b1", 1, "reboot", at=t0), ev("D", "b1", 2, "authorize", at=t0),
            ev("D", "b1", 3, "released", at=t0),
            ev("D", "b1", 4, "disconnect", at=t1),
            ev("D", "b1", 5, "released", at=t1),
            ev("D", "b2", 1, "reboot", at=t2),
            ev("D", "b1", 6, "released", at=t2),
            ev("D", "b2", 2, "authorize", at=t2),
            ev("D", "b2", 3, "snapshot", at=t2, observed_state="idle"),
        ],
        expected_states={"D": SeatState.ELIGIBLE},
        expected_allowed={"D": True},
        expected_decisions={"ignored_stale_boot": 1},
    )

    revoke = Scenario(
        name="revoke_and_maintenance",
        description="维护与撤回授权：状态保持禁用，未授权即使释放也不得计算",
        events=[
            ev("M", "b1", 1, "reboot", at=t0), ev("M", "b1", 2, "authorize", at=t0),
            ev("M", "b1", 3, "released", at=t0),
            ev("M", "b1", 4, "maintenance", at=t1),
            ev("M", "b1", 5, "released", at=t1),
            ev("M", "b1", 6, "snapshot", at=t2, observed_state="idle"),
            ev("M", "b1", 7, "revoke", at=t2),
            ev("M", "b1", 8, "released", at=t2),
        ],
        expected_states={"M": SeatState.UNKNOWN},
        expected_allowed={"M": False},
    )

    return {s.name: s for s in (swap, overnight, ordering, disconnect, revoke)}


SCENARIOS = _scenarios()


def check_scenarios() -> list[tuple[str, bool, list[str]]]:
    """Run all synthetic scenarios and verify states, permissions and decisions."""
    results = []
    for name, scenario in SCENARIOS.items():
        tracker = SeatTracker(window=scenario.window)
        tracker.replay(scenario.events)
        problems: list[str] = []

        for point in scenario.checkpoints:
            if point.after > len(scenario.events):
                problems.append(f"checkpoint after {point.after} exceeds event count")
                continue
            sub = SeatTracker(window=scenario.window)
            sub.replay(scenario.events[:point.after])
            for seat, expected in point.expected.items():
                actual = sub.compute_allowed(seat, point.now)
                if actual != expected:
                    problems.append(f"checkpoint after={point.after} seat={seat}: "
                                    f"expected allowed={expected}, got {actual}")

        for seat, expected_state in scenario.expected_states.items():
            record = tracker.records.get(seat)
            actual = record.state if record else None
            if actual != expected_state:
                problems.append(f"seat={seat}: expected {expected_state.value}, got {actual}")
        for seat, expected_allowed in scenario.expected_allowed.items():
            actual = tracker.compute_allowed(seat, scenario.now)
            if actual != expected_allowed:
                problems.append(f"seat={seat}: expected allowed={expected_allowed}, got {actual}")
        counts = Counter(step.decision.value for step in tracker.history)
        for decision, expected_count in scenario.expected_decisions.items():
            if counts[decision] != expected_count:
                problems.append(f"decision={decision}: expected {expected_count}, got {counts[decision]}")
        results.append((name, not problems, problems))
    return results


def _serialize_step(step: ReplayStep) -> dict[str, object]:
    return {
        "seat_id": step.event.seat_id,
        "boot_id": step.event.boot_id,
        "sequence": step.event.sequence,
        "kind": step.event.kind.value,
        "decision": step.decision.value,
        "state": step.state.value,
        "compute_allowed": step.compute_allowed,
        "reason": step.reason,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="run all synthetic scenarios and assert expected outcomes")
    parser.add_argument("--list", action="store_true", help="list synthetic scenarios")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), help="replay one scenario")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    args = parser.parse_args()

    if args.list:
        for name, scenario in SCENARIOS.items():
            print(f"{name:24} {scenario.description}")
        return

    if args.check:
        results = check_scenarios()
        if args.json:
            print(json.dumps([{"scenario": n, "ok": ok, "problems": p}
                              for n, ok, p in results], ensure_ascii=False, indent=2))
        else:
            for name, ok, problems in results:
                print(f"[{'PASS' if ok else 'FAIL'}] {name}")
                for problem in problems:
                    print(f"    - {problem}")
        if not all(ok for _, ok, _ in results):
            raise SystemExit(1)
        return

    scenario = SCENARIOS[args.scenario or "swap_a_to_b"]
    tracker = SeatTracker(window=scenario.window)
    tracker.replay(scenario.events)
    if args.json:
        print(json.dumps({"scenario": scenario.name,
                          "steps": [_serialize_step(s) for s in tracker.history],
                          "final": tracker.view(scenario.now)},
                         ensure_ascii=False, indent=2))
    else:
        print(f"Scenario: {scenario.name} - {scenario.description}")
        for i, step in enumerate(tracker.history, 1):
            print(f"{i:2}. {step.event.seat_id} b={step.event.boot_id} "
                  f"seq={step.event.sequence} {step.event.kind.value:12} "
                  f"-> {step.decision.value:22} state={step.state.value:9} "
                  f"allowed={step.compute_allowed} ({step.reason})")
        print("Final:", json.dumps(tracker.view(scenario.now), ensure_ascii=False))


if __name__ == "__main__":
    main()
