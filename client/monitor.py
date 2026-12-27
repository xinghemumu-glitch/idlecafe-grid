"""Monitor process: converts local triggers into the named stop signal.

Triggers implemented for synthetic E1 trials:
  * simulated customer arrival at --customer-at seconds after monitor start
  * appearance of --manual-stop-file (operator stop)
  * lease file missing/expired (controller silence)
Real seat events belong in an adapter fed by the authorized billing interface;
this prototype never reads billing databases or customer data.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client.clock import mono  # noqa: E402
from client.lease import read_lease  # noqa: E402
from client.stop_signal import StopSignal  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signal", required=True)
    parser.add_argument("--lease-file", type=Path)
    parser.add_argument("--manual-stop-file", type=Path)
    parser.add_argument("--customer-at", type=float, default=None,
                        help="simulated customer arrival, seconds after monitor start")
    parser.add_argument("--max-seconds", type=float, default=30.0)
    parser.add_argument("--poll-ms", type=float, default=2.0)
    parser.add_argument("--ready-file", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    start = mono()
    event_mono = None
    trigger = None
    with StopSignal(args.signal) as signal:
        if args.ready_file:
            args.ready_file.write_text("ready", encoding="utf-8")
        while mono() - start < args.max_seconds:
            now = mono()
            if args.customer_at is not None and now - start >= args.customer_at:
                event_mono = start + args.customer_at
                trigger = "simulated_customer_arrival"
                break
            if args.manual_stop_file is not None and args.manual_stop_file.exists():
                event_mono = now
                trigger = "manual_stop_file"
                break
            if args.lease_file is not None:
                lease = read_lease(args.lease_file)
                if lease is None or not lease.valid_at(now):
                    event_mono = lease.expires_mono if lease is not None else now
                    trigger = "lease_expired" if lease is not None else "lease_missing"
                    break
            time.sleep(max(0.0005, args.poll_ms / 1000.0))
        detected = mono()
        if trigger is not None:
            signal.set()
        signaled = mono()
        result = {
            "role": "monitor", "pid": os.getpid(), "result": "signaled" if trigger else "timeout",
            "trigger": trigger, "event_mono": event_mono, "detected_mono": detected,
            "signaled_mono": signaled,
            "detect_latency_ms": ((detected - event_mono) * 1000.0) if event_mono is not None else None,
        }
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"result": result["result"], "trigger": trigger}))


if __name__ == "__main__":
    main()
