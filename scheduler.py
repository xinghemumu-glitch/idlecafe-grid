"""Deterministic single-node simulator. No device or network access."""
from collections import deque
from dataclasses import dataclass
from math import isfinite


@dataclass
class Node:
    seen: float = -1
    state: str = "UNKNOWN"
    free: float = 0
    job: str | None = None
    stopped: bool = False
    releasing: bool = False
    target: str = "UNKNOWN"


@dataclass
class Request:
    gib: float
    retries: int
    attempt: int = 0
    status: str = "queued"
    emitted: bool = False


@dataclass(frozen=True)
class InterruptionReport:
    request: str
    reason: str
    node: str
    attempt: int
    retry: bool
    status: str


class Scheduler:
    def __init__(self, ttl=6):
        if not isfinite(ttl) or ttl <= 0:
            raise ValueError("ttl")
        self.ttl, self.now = ttl, 0
        self.nodes, self.requests = {}, {}
        self.queue, self.reports = deque(), []

    def tick(self, now):
        if not isfinite(now) or now < self.now:
            raise ValueError("use a monotonic clock")
        self.now = now
        for key, n in self.nodes.items():
            if not n.stopped and now - n.seen >= self.ttl:
                self._withdraw(key, "OFFLINE", "timeout")

    def _withdraw(self, key, target, reason):
        n = self.nodes[key]
        n.target = target
        if n.job is not None:
            rid, n.job = n.job, None
            r = self.requests[rid]
            retry = not r.emitted and r.attempt <= r.retries
            if retry:
                self.queue.appendleft(rid)
            r.status = "queued" if retry else ("failed" if reason == "failure" else "interrupted")
            self.reports.append(InterruptionReport(rid, reason, key, r.attempt, retry, r.status))
            n.releasing = True
        n.state = "YIELDING" if n.releasing and target not in ("STOPPED", "OFFLINE") else target

    def heartbeat(self, key, now, session="unknown", free=0, healthy=True):
        self.tick(now)
        n = self.nodes.setdefault(key, Node())
        if now <= n.seen or n.stopped:
            return
        n.seen = now
        if not healthy or not isfinite(free) or free < 0:
            self._withdraw(key, "UNKNOWN", "monitor")
        elif session != "idle":
            self._withdraw(key, "CUSTOMER" if session == "customer" else "UNKNOWN", session)
        elif n.releasing:
            n.target = "UNKNOWN"
        elif n.job is None:
            n.free = free
            n.state = "UNKNOWN" if n.state == "CUSTOMER" else "IDLE"

    def released(self, key):
        n = self.nodes[key]
        if n.releasing:
            n.releasing = False
            n.state = "STOPPED" if n.stopped else n.target

    def stop(self, key):
        self.nodes[key].stopped = True
        self._withdraw(key, "STOPPED", "local_stop")

    def resume(self, key):
        n = self.nodes[key]
        if n.stopped:
            n.stopped = False
            n.state = n.target = "UNKNOWN"

    def submit(self, rid, gib, retries=1):
        if not rid or rid in self.requests or not isfinite(gib) or gib <= 0 or retries not in (0, 1):
            raise ValueError("invalid or duplicate request")
        self.requests[rid] = Request(gib, retries)
        self.queue.append(rid)

    def dispatch(self, now):
        self.tick(now)
        assigned = []
        while self.queue:
            rid = self.queue[0]
            r = self.requests[rid]
            choice = min(((n.free, k) for k, n in self.nodes.items()
                          if n.state == "IDLE" and n.free >= r.gib), default=None)
            if not choice:
                break
            n = self.nodes[choice[1]]
            n.job, n.state = self.queue.popleft(), "COMPUTING"
            r.status = "running"
            r.attempt += 1
            assigned.append((choice[1], rid, r.attempt))
        return assigned

    def event(self, key, rid, attempt, kind, now):
        self.tick(now)
        n, r = self.nodes[key], self.requests[rid]
        if n.job != rid or r.attempt != attempt:
            return False
        if kind == "output":
            r.emitted = True
        elif kind == "failure":
            self._withdraw(key, "UNKNOWN", "failure")
        elif kind == "complete":
            r.status, n.state, n.job = "completed", "UNKNOWN", None
        else:
            raise ValueError(kind)
        return True

    def complete(self, key, rid, attempt, now):
        return self.event(key, rid, attempt, "complete", now)


if __name__ == "__main__":
    s = Scheduler()
    s.heartbeat("38", 0, "idle", 6)
    s.heartbeat("41", 0, "idle", 12)
    s.submit("R", 5)
    print(s.dispatch(0))
    s.heartbeat("38", 1, "customer")
    print(s.reports[-1])
    s.released("38")
    print(s.dispatch(2))
    s.complete("41", "R", 2, 3)
    print(s.requests["R"].status)
