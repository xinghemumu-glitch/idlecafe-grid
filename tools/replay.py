"""Offline replay of the IdleCafe Grid seat state machine on synthetic events (#4).

The replay consumes JSONL events in arrival order.  It never touches billing
databases, customer identity or real machines.  Time comes from ``ts_ms``
(wall clock, for humans) and ``mono_ms`` (local monotonic clock, defaulting to
``ts_ms``); leases expire on ``mono_ms`` only.

Event types
-----------
session    boot_id, sequence, state, source?        billing/seat state change
snapshot   boot_id, sequence, state, source?        full resync after a gap
authorize  boot_id, granted                         store-side authorization
lease      boot_id, lease_ms                        controller grants/renews a lease
probe      boot_id, ok                              instance probe result while LOADING
work       boot_id, action=assign|finish            controller work hand-off
local_stop reason?, boot_id?                        local stop request (customer, admin, ...)
released   boot_id, ok?                             local release finished / failed
recheck    boot_id                                  operator asks to re-verify a BLOCKED seat
monitor    boot_id, ok                              monitor health
clock      mono_ms, ts_ms?                          advance time without another event
"""

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

NODE_STATES = ("UNKNOWN", "ELIGIBLE", "LOADING", "READY", "BUSY", "RELEASING", "BLOCKED")
ACTIVE = ("LOADING", "READY", "BUSY")
SESSION_STATES = ("IDLE", "LOGIN", "RESERVED", "OCCUPIED", "LOCKED", "SWITCHING",
                  "CHECKOUT", "MAINTENANCE", "UNKNOWN")
EVENT_TYPES = ("session", "snapshot", "authorize", "lease", "probe", "work",
               "local_stop", "released", "recheck", "monitor", "clock")
STAT_KEYS = ("events", "transitions", "ignored", "rejected", "stops", "work_assigned",
             "work_rejected", "lease_expired", "old_boot_ignored", "duplicates_ignored",
             "sequence_gaps", "releases", "release_failures", "reboots", "rebooted_active")


class EventError(ValueError):
    """A malformed event or clock in the input stream."""


@dataclass
class Seat:
    seat_id: str
    boot_id: str | None = None
    known_boots: set[str] = field(default_factory=set)
    state: str = "UNKNOWN"
    authorized: bool = False
    monitor_ok: bool = True
    session_state: str = "UNKNOWN"
    expected_seq: int | None = None
    sync_required: bool = False
    lease_expires: float | None = None
    lease_ms: float | None = None
    quarantine: bool = False
    stats: dict[str, Any] = field(default_factory=lambda: {k: 0 for k in STAT_KEYS} | {"stop_reasons": {}})


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise EventError(message)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class ReplayEngine:
    def __init__(self) -> None:
        self.seats: dict[str, Seat] = {}
        self.now: float | None = None
        self.trace: list[dict[str, Any]] = []
        self.event_count = 0
        self._index = -1

    # ------------------------------------------------------------------ helpers
    def _seat(self, seat_id: str) -> Seat:
        if seat_id not in self.seats:
            self.seats[seat_id] = Seat(seat_id)
        return self.seats[seat_id]

    def _emit(self, seat: Seat, event: dict[str, Any], before: str, after: str,
              action: str, reason: str | None = None) -> None:
        self.trace.append({
            "i": self._index, "ts_ms": event.get("ts_ms"), "mono_ms": event.get("mono_ms", event.get("ts_ms")),
            "type": event.get("type"), "seat_id": seat.seat_id, "boot_id": event.get("boot_id"),
            "action": action, "from": before, "to": after, "reason": reason,
        })

    def _transition(self, seat: Seat, event: dict[str, Any], to_state: str, reason: str) -> None:
        before = seat.state
        seat.state = to_state
        seat.stats["transitions"] += 1
        self._emit(seat, event, before, to_state, "transition", reason)

    def _stop(self, seat: Seat, reason: str, event: dict[str, Any]) -> None:
        """Local stop: never waits for the controller; drops any lease immediately."""
        seat.lease_expires = None
        seat.lease_ms = None
        before = seat.state
        if before in ACTIVE:
            seat.state = "RELEASING"
            seat.stats["stops"] += 1
            seat.stats["stop_reasons"][reason] = seat.stats["stop_reasons"].get(reason, 0) + 1
            if reason == "lease_expired":
                seat.stats["lease_expired"] += 1
            self._emit(seat, event, before, "RELEASING", "stop", reason)
        elif before == "ELIGIBLE":
            seat.state = "BLOCKED"
            seat.stats["stops"] += 1
            seat.stats["stop_reasons"][reason] = seat.stats["stop_reasons"].get(reason, 0) + 1
            self._emit(seat, event, before, "BLOCKED", "stop", reason)
        else:
            self._emit(seat, event, before, before, "info", f"stop_signal:{reason}")

    def _expire(self, now: float) -> None:
        timer = {"type": "timer", "ts_ms": now, "mono_ms": now}
        for seat in self.seats.values():
            if seat.lease_expires is not None and now >= seat.lease_expires:
                if seat.state in ACTIVE:
                    self._stop(seat, "lease_expired", timer)
                seat.lease_expires = None
                seat.lease_ms = None

    def _check_boot(self, seat: Seat, event: dict[str, Any]) -> bool:
        boot_id = event.get("boot_id")
        _require(isinstance(boot_id, str) and bool(boot_id), "boot_id must be a non-empty string")
        if seat.boot_id == boot_id:
            return True
        if boot_id in seat.known_boots:
            seat.stats["old_boot_ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", "old_boot")
            return False
        # A boot_id never seen before: this machine restarted (or this is its first event).
        if seat.boot_id is not None:
            before = seat.state
            seat.stats["reboots"] += 1
            if before in ACTIVE:
                seat.stats["rebooted_active"] += 1
            self._emit(seat, event, before, "UNKNOWN", "reboot", "new_boot_id")
        seat.known_boots.add(boot_id)
        seat.boot_id = boot_id
        seat.state = "UNKNOWN"
        seat.authorized = False
        seat.monitor_ok = True
        seat.session_state = "UNKNOWN"
        seat.expected_seq = None
        seat.sync_required = False
        seat.lease_expires = None
        seat.lease_ms = None
        seat.quarantine = False
        return True

    def _apply_session_state(self, seat: Seat, new_state: str, event: dict[str, Any]) -> None:
        seat.session_state = new_state
        if new_state != "IDLE":
            self._stop(seat, f"session_{new_state.lower()}", event)
        elif (seat.state == "UNKNOWN" and seat.authorized and seat.monitor_ok
              and not seat.sync_required):
            self._transition(seat, event, "ELIGIBLE", "authorized_and_idle")

    def _maybe_eligible(self, seat: Seat, event: dict[str, Any]) -> None:
        if (seat.state == "UNKNOWN" and seat.authorized and seat.monitor_ok
                and seat.session_state == "IDLE" and not seat.sync_required):
            self._transition(seat, event, "ELIGIBLE", "authorized_and_idle")

    # ------------------------------------------------------------------ events
    def apply(self, event: dict[str, Any]) -> None:
        _require(isinstance(event, dict), "event must be a JSON object")
        self._index += 1
        self.event_count += 1
        kind = event.get("type")
        _require(kind in EVENT_TYPES, f"unknown event type {kind!r}")

        if kind == "clock":
            mono = event.get("mono_ms")
            _require(_is_number(mono), "clock requires numeric mono_ms")
            _require(self.now is None or mono >= self.now, "mono_ms must not go backwards")
            self.now = float(mono)
            self._expire(self.now)
            return

        ts_ms = event.get("ts_ms")
        _require(_is_number(ts_ms), "ts_ms must be numeric")
        mono = event.get("mono_ms", ts_ms)
        _require(_is_number(mono), "mono_ms must be numeric")
        _require(self.now is None or mono >= self.now, "mono_ms must not go backwards")
        self.now = float(mono)
        self._expire(self.now)

        seat_id = event.get("seat_id")
        _require(isinstance(seat_id, str) and bool(seat_id), "seat_id must be a non-empty string")
        seat = self._seat(seat_id)
        seat.stats["events"] += 1

        if kind == "session":
            self._on_session(seat, event)
        elif kind == "snapshot":
            self._on_snapshot(seat, event)
        elif kind == "authorize":
            self._on_authorize(seat, event)
        elif kind == "lease":
            self._on_lease(seat, event)
        elif kind == "probe":
            self._on_probe(seat, event)
        elif kind == "work":
            self._on_work(seat, event)
        elif kind == "local_stop":
            self._on_local_stop(seat, event)
        elif kind == "released":
            self._on_released(seat, event)
        elif kind == "recheck":
            self._on_recheck(seat, event)
        elif kind == "monitor":
            self._on_monitor(seat, event)

    def _session_fields(self, event: dict[str, Any]) -> tuple[int, str]:
        seq = event.get("sequence")
        _require(isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0,
                 "sequence must be a non-negative integer")
        state = event.get("state")
        _require(state in SESSION_STATES, f"state must be one of {SESSION_STATES}")
        return seq, state

    def _on_session(self, seat: Seat, event: dict[str, Any]) -> None:
        seq, state = self._session_fields(event)
        if not self._check_boot(seat, event):
            return
        if seat.sync_required:
            seat.stats["ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", "awaiting_snapshot")
            return
        if seat.expected_seq is None:
            seat.expected_seq = seq
        if seq < seat.expected_seq:
            seat.stats["duplicates_ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", "duplicate_or_out_of_order")
            return
        if seq > seat.expected_seq:
            seat.stats["sequence_gaps"] += 1
            self._emit(seat, event, seat.state, seat.state, "gap",
                       f"expected {seat.expected_seq}, got {seq}")
            seat.expected_seq = seq + 1
            seat.sync_required = True
            self._stop(seat, "sequence_gap", event)
            return
        seat.expected_seq = seq + 1
        self._apply_session_state(seat, state, event)

    def _on_snapshot(self, seat: Seat, event: dict[str, Any]) -> None:
        seq, state = self._session_fields(event)
        if not self._check_boot(seat, event):
            return
        if (not seat.sync_required and seat.expected_seq is not None
                and seq < seat.expected_seq):
            seat.stats["duplicates_ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", "stale_snapshot")
            return
        seat.expected_seq = seq + 1
        seat.sync_required = False
        self._emit(seat, event, seat.state, seat.state, "info", "snapshot_synced")
        self._apply_session_state(seat, state, event)

    def _on_authorize(self, seat: Seat, event: dict[str, Any]) -> None:
        granted = event.get("granted")
        _require(isinstance(granted, bool), "granted must be a boolean")
        if not self._check_boot(seat, event):
            return
        seat.authorized = granted
        if granted:
            self._maybe_eligible(seat, event)
        elif seat.state in ACTIVE or seat.state == "ELIGIBLE":
            self._stop(seat, "authorization_revoked", event)
        else:
            self._emit(seat, event, seat.state, seat.state, "info", "authorization_revoked")

    def _on_lease(self, seat: Seat, event: dict[str, Any]) -> None:
        lease_ms = event.get("lease_ms")
        _require(_is_number(lease_ms) and lease_ms > 0, "lease_ms must be a positive number")
        if not self._check_boot(seat, event):
            return
        assert self.now is not None
        if (seat.state == "ELIGIBLE" and seat.authorized and seat.monitor_ok
                and not seat.sync_required and seat.session_state == "IDLE"):
            seat.lease_ms = float(lease_ms)
            seat.lease_expires = self.now + float(lease_ms)
            self._transition(seat, event, "LOADING", "lease_granted")
        elif seat.state in ACTIVE:
            seat.lease_ms = float(lease_ms)
            seat.lease_expires = self.now + float(lease_ms)
            self._emit(seat, event, seat.state, seat.state, "info", "lease_renewed")
        else:
            seat.stats["ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", f"lease_while_{seat.state.lower()}")

    def _on_probe(self, seat: Seat, event: dict[str, Any]) -> None:
        ok = event.get("ok")
        _require(isinstance(ok, bool), "ok must be a boolean")
        if not self._check_boot(seat, event):
            return
        if seat.state != "LOADING":
            seat.stats["ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", "probe_while_not_loading")
            return
        if ok:
            self._transition(seat, event, "READY", "probe_passed")
        else:
            self._stop(seat, "probe_failed", event)

    def _on_work(self, seat: Seat, event: dict[str, Any]) -> None:
        action = event.get("action")
        _require(action in ("assign", "finish"), "work.action must be assign or finish")
        if not self._check_boot(seat, event):
            return
        if action == "assign":
            if seat.state == "READY":
                seat.stats["work_assigned"] += 1
                self._transition(seat, event, "BUSY", "work_assigned")
            else:
                seat.stats["work_rejected"] += 1
                self._emit(seat, event, seat.state, seat.state, "rejected",
                           f"assign_while_{seat.state.lower()}")
        elif seat.state == "BUSY":
            self._transition(seat, event, "READY", "work_finished")
        else:
            self._emit(seat, event, seat.state, seat.state, "ignored", "finish_while_not_busy")

    def _on_local_stop(self, seat: Seat, event: dict[str, Any]) -> None:
        if "boot_id" in event and not self._check_boot(seat, event):
            return
        reason = event.get("reason", "local_stop")
        _require(isinstance(reason, str) and bool(reason), "reason must be a non-empty string")
        self._stop(seat, reason, event)

    def _on_released(self, seat: Seat, event: dict[str, Any]) -> None:
        ok = event.get("ok", True)
        _require(isinstance(ok, bool), "ok must be a boolean")
        if not self._check_boot(seat, event):
            return
        if seat.state != "RELEASING":
            seat.stats["ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", "released_while_not_releasing")
            return
        seat.stats["releases"] += 1
        seat.quarantine = not ok
        if not ok:
            seat.stats["release_failures"] += 1
        self._transition(seat, event, "BLOCKED", "released" if ok else "quarantined")

    def _on_recheck(self, seat: Seat, event: dict[str, Any]) -> None:
        if not self._check_boot(seat, event):
            return
        if seat.state != "BLOCKED":
            seat.stats["ignored"] += 1
            self._emit(seat, event, seat.state, seat.state, "ignored", "recheck_while_not_blocked")
            return
        self._transition(seat, event, "UNKNOWN", "recheck")
        self._maybe_eligible(seat, event)

    def _on_monitor(self, seat: Seat, event: dict[str, Any]) -> None:
        ok = event.get("ok")
        _require(isinstance(ok, bool), "ok must be a boolean")
        if not self._check_boot(seat, event):
            return
        seat.monitor_ok = ok
        if ok:
            self._emit(seat, event, seat.state, seat.state, "info", "monitor_ok")
            self._maybe_eligible(seat, event)
        else:
            self._stop(seat, "monitor_anomaly", event)

    # ------------------------------------------------------------------ output
    def summary(self) -> dict[str, Any]:
        seats: dict[str, Any] = {}
        for seat_id, seat in sorted(self.seats.items()):
            seats[seat_id] = {
                "final_state": seat.state,
                "boot_id": seat.boot_id,
                "session_state": seat.session_state,
                "authorized": seat.authorized,
                "monitor_ok": seat.monitor_ok,
                "sync_required": seat.sync_required,
                "lease_active": seat.lease_expires is not None,
                "quarantine": seat.quarantine,
                "stats": seat.stats,
            }
        return {"events": self.event_count, "trace_entries": len(self.trace), "seats": seats}


def run(events: Iterable[dict[str, Any]]) -> ReplayEngine:
    engine = ReplayEngine()
    for event in events:
        engine.apply(event)
    return engine


def load_events(path: str | Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise EventError(f"line {number}: {exc}") from exc
    return events


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("events", type=Path, help="JSONL synthetic event stream")
    parser.add_argument("--trace", type=Path, help="Write the transition trace as JSONL")
    parser.add_argument("--summary", type=Path, help="Write the summary JSON here")
    parser.add_argument("--expect", action="append", default=[], metavar="SEAT=STATE",
                        help="Fail unless SEAT ends in STATE (repeatable)")
    args = parser.parse_args()

    engine = ReplayEngine()
    try:
        events = load_events(args.events)
        for event in events:
            engine.apply(event)
    except (EventError, OSError) as exc:
        print(f"replay error: {exc}", file=sys.stderr)
        raise SystemExit(2)

    summary = engine.summary()
    if args.trace:
        args.trace.parent.mkdir(parents=True, exist_ok=True)
        args.trace.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in engine.trace),
                              encoding="utf-8")
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    failed = []
    for item in args.expect:
        seat_id, _, expected = item.partition("=")
        actual = summary["seats"].get(seat_id, {}).get("final_state")
        if actual != expected:
            failed.append(f"{seat_id}: expected {expected}, got {actual}")
    if failed:
        print("expectation failed: " + "; ".join(failed), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
