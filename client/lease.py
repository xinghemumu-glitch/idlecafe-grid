"""Short-lived compute lease judged only by the local monotonic clock.

The controller (or the trial orchestrator) renews the lease file atomically.
Worker and monitor read it independently, so a silent controller or a dead
peer process still results in a local stop once the lease expires.

Windows note: replacing or opening the file while another process has it open
can raise a sharing violation (PermissionError).  Both sides retry briefly; a
transient collision must never be mistaken for an expired lease.
"""

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from client.clock import mono


@dataclass(frozen=True)
class Lease:
    lease_id: str
    expires_mono: float
    lease_s: float

    def valid_at(self, now_mono: float | None = None) -> bool:
        now = mono() if now_mono is None else now_mono
        return now < self.expires_mono

    def remaining_s(self, now_mono: float | None = None) -> float:
        now = mono() if now_mono is None else now_mono
        return self.expires_mono - now


def grant(lease_id: str, lease_s: float, now_mono: float | None = None) -> Lease:
    if lease_s <= 0:
        raise ValueError("lease_s must be positive")
    now = mono() if now_mono is None else now_mono
    return Lease(lease_id=lease_id, expires_mono=now + lease_s, lease_s=float(lease_s))


def renew_file(path: str | Path, lease_id: str, lease_s: float,
               now_mono: float | None = None, retries: int = 100) -> Lease:
    lease = grant(lease_id, lease_s, now_mono)
    target = Path(path)
    temporary = target.with_name(target.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps({
        "lease_id": lease.lease_id, "expires_mono": lease.expires_mono, "lease_s": lease.lease_s,
    }), encoding="utf-8")
    for attempt in range(retries):
        try:
            os.replace(temporary, target)
            return lease
        except PermissionError:
            if attempt == retries - 1:
                raise
            time.sleep(0.002)
    return lease


def read_lease(path: str | Path, retries: int = 50) -> Lease | None:
    target = Path(path)
    for attempt in range(retries):
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return Lease(str(data["lease_id"]), float(data["expires_mono"]), float(data.get("lease_s", 0.0)))
        except PermissionError:
            # Transient sharing violation while the controller replaces the file.
            if attempt == retries - 1:
                return None
            time.sleep(0.002)
        except (OSError, ValueError, KeyError, TypeError):
            return None
    return None
