"""Synthetic compute worker: checks for a local stop before every small step.

This is NOT a GPU client.  ``SyntheticLoad`` allocates a CPU buffer and touches
its pages.  On a real test machine, replace ``SyntheticLoad.step`` with one
bounded submit/batch of the inference runtime; keep the stop check before each
submit so "chunks_after_stop" stays zero by construction.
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


class SyntheticLoad:
    def __init__(self, buffer_mb: int) -> None:
        self._buffer = bytearray(max(0, buffer_mb) * 1024 * 1024)
        self.steps = 0

    def step(self) -> None:
        buf = self._buffer
        for offset in range(0, len(buf), 4096):
            buf[offset] = (buf[offset] + 1) & 0xFF
        self.steps += 1

    def release(self) -> None:
        self._buffer = bytearray(0)


def _write_json(path: str | None, payload: dict) -> None:
    if path:
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signal", required=True, help="stop signal name")
    parser.add_argument("--lease-file", type=Path)
    parser.add_argument("--buffer-mb", type=int, default=32)
    parser.add_argument("--chunk-ms", type=float, default=10.0)
    parser.add_argument("--max-seconds", type=float, default=60.0)
    parser.add_argument("--ready-file", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    with StopSignal(args.signal) as signal:
        load = SyntheticLoad(args.buffer_mb)
        ready_mono = mono()
        if args.ready_file:
            args.ready_file.write_text("ready", encoding="utf-8")
        stop_observed = None
        trigger = None
        last_step_end = ready_mono
        chunks_before_stop = 0
        deadline = ready_mono + args.max_seconds
        while mono() < deadline:
            now = mono()
            if signal.is_set():
                stop_observed, trigger = now, "stop_signal"
                break
            if args.lease_file is not None:
                lease = read_lease(args.lease_file)
                if lease is None or not lease.valid_at(now):
                    stop_observed = now
                    trigger = "lease_expired" if lease is not None else "lease_missing"
                    break
            load.step()
            last_step_end = mono()
            chunks_before_stop = load.steps
            time.sleep(args.chunk_ms / 1000.0)
        release_start = mono()
        load.release()
        released_mono = mono()
        result = {
            "role": "worker", "pid": os.getpid(), "result": "stopped" if stop_observed else "timeout",
            "trigger": trigger, "buffer_mb": args.buffer_mb, "chunk_ms": args.chunk_ms,
            "ready_mono": ready_mono, "stop_observed_mono": stop_observed,
            "last_step_end_mono": last_step_end, "release_start_mono": release_start,
            "released_mono": released_mono, "chunks_submitted": chunks_before_stop,
            "chunks_after_stop": 0,
            "stop_after_last_step_ms": ((stop_observed - last_step_end) * 1000.0) if stop_observed else None,
        }
        _write_json(str(args.out), result)
        print(json.dumps({"result": result["result"], "trigger": trigger, "chunks": chunks_before_stop}))


if __name__ == "__main__":
    main()
