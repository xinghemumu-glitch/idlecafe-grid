"""E1 synthetic local-yield trials: orchestrator, metrics and report.

Scenarios (all use a CPU buffer as synthetic load, no GPU):
  customer_arrival      monitor gets a simulated billing event; worker stops on the named event
  manual_stop           operator stop file; monitor signals the named event
  controller_disconnect lease is no longer renewed; monitor and worker both see expiry
  monitor_killed        monitor process is killed and the lease is not renewed; worker stops on expiry alone
  monitor_absent        no monitor process at all; worker stops on lease expiry alone

Timestamps are taken with mono() inside each process.  On Windows
this clock is system-wide, so values from worker, monitor and orchestrator are
comparable.  Reported numbers are harness mechanics only; they do not verify
GPU memory release or game experience (E1/E2 on real hardware remain untested).
"""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client.stop_signal import StopSignal  # noqa: E402
from client.clock import mono  # noqa: E402
from client.lease import renew_file  # noqa: E402
from tools.stats import fmt, summarize  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ("customer_arrival", "manual_stop", "controller_disconnect", "monitor_killed", "monitor_absent")


def _wait_for(path: Path, proc: subprocess.Popen | None, timeout: float = 20.0) -> None:
    deadline = mono() + timeout
    while mono() < deadline:
        if path.exists():
            return
        if proc is not None and proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise RuntimeError(f"process exited before ready ({proc.returncode}): {out} {err}")
        time.sleep(0.005)
    raise RuntimeError(f"timed out waiting for {path}")


def run_trial(index: int, scenario: str, args: argparse.Namespace) -> dict:
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario}")
    workdir = Path(tempfile.mkdtemp(prefix="idlecafe-trial-"))
    tag = f"{scenario}-{os.getpid()}-{index}-{time.time_ns()}"
    signal_name = "trial-" + tag
    lease_file = workdir / "lease.json"
    lease_id = "lease-" + tag
    worker_ready, monitor_ready = workdir / "worker.ready", workdir / "monitor.ready"
    worker_out, monitor_out = workdir / "worker.json", workdir / "monitor.json"
    manual_file = workdir / "manual.stop"
    owner = StopSignal(signal_name)
    worker = monitor = None
    try:
        renew_file(lease_file, lease_id, args.lease_s)
        worker = subprocess.Popen(
            [sys.executable, "-m", "client.worker", "--signal", signal_name, "--lease-file", str(lease_file),
             "--buffer-mb", str(args.buffer_mb), "--chunk-ms", str(args.chunk_ms),
             "--max-seconds", str(args.max_seconds), "--ready-file", str(worker_ready), "--out", str(worker_out)],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if scenario != "monitor_absent":
            command = [sys.executable, "-m", "client.monitor", "--signal", signal_name,
                       "--lease-file", str(lease_file), "--max-seconds", str(args.lease_s + 10.0),
                       "--ready-file", str(monitor_ready), "--out", str(monitor_out)]
            if scenario == "customer_arrival":
                command += ["--customer-at", str(args.trigger_at)]
            if scenario == "manual_stop":
                command += ["--manual-stop-file", str(manual_file)]
            monitor = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            _wait_for(monitor_ready, monitor)
        _wait_for(worker_ready, worker)

        renew_file(lease_file, lease_id, args.lease_s)
        last_renew = mono()
        t_ready = last_renew
        trigger_time = t_ready + args.trigger_at
        renewing = True
        t_event = None
        monitor_killed = False
        monitor_exit_code = None
        while worker.poll() is None:
            now = mono()
            if scenario in ("controller_disconnect", "monitor_killed", "monitor_absent") and now >= trigger_time:
                renewing = False
            if renewing and now - last_renew >= args.renew_interval:
                last_renew = now
                renew_file(lease_file, lease_id, args.lease_s)
            if scenario == "manual_stop" and t_event is None and now >= trigger_time:
                manual_file.write_text("stop", encoding="utf-8")
                t_event = mono()
            if scenario == "monitor_killed" and not monitor_killed and now >= trigger_time:
                assert monitor is not None
                monitor.kill()
                monitor.wait(timeout=5)
                monitor_killed = True
                monitor_exit_code = monitor.returncode
            if now > t_ready + args.max_seconds + 10.0:
                break
            time.sleep(0.002)
        worker_stdout, worker_stderr = worker.communicate(timeout=10)
        if monitor is not None and not monitor_killed:
            try:
                monitor_stdout, monitor_stderr = monitor.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                monitor.kill()
                monitor_stdout, monitor_stderr = monitor.communicate(timeout=5)
        elif monitor is not None:
            monitor_stdout, monitor_stderr = monitor.communicate(timeout=5)
            monitor_exit_code = monitor.returncode
        else:
            monitor_stdout = monitor_stderr = ""

        if not worker_out.exists():
            raise RuntimeError(f"worker produced no result: {worker_stdout} {worker_stderr}")
        w = json.loads(worker_out.read_text(encoding="utf-8"))
        m = None
        if monitor_out.exists() and not monitor_killed:
            m = json.loads(monitor_out.read_text(encoding="utf-8"))

        detection_ms = None
        monitor_detect_ms = None
        if scenario in ("customer_arrival", "manual_stop"):
            if m is None or m.get("event_mono") is None:
                raise RuntimeError(f"monitor did not signal: {m} {monitor_stderr}")
            event_mono = m["event_mono"] if scenario == "customer_arrival" else t_event
            detection_ms = (m["detected_mono"] - event_mono) * 1000.0
            stop_ms = (w["stop_observed_mono"] - m["detected_mono"]) * 1000.0 if w["stop_observed_mono"] else None
            release_ms = (w["released_mono"] - event_mono) * 1000.0
            stop_from_event_ms = (w["stop_observed_mono"] - event_mono) * 1000.0 if w["stop_observed_mono"] else None
        else:
            event_mono = last_renew + args.lease_s
            stop_from_event_ms = (w["stop_observed_mono"] - event_mono) * 1000.0 if w["stop_observed_mono"] else None
            stop_ms = None  # no delivered signal: the stop trigger is local lease expiry
            release_ms = (w["released_mono"] - event_mono) * 1000.0
            if m is not None and m.get("event_mono") is not None:
                monitor_detect_ms = (m["detected_mono"] - m["event_mono"]) * 1000.0
        return {
            "index": index, "scenario": scenario, "worker_result": w["result"], "worker_trigger": w["trigger"],
            "monitor_result": (m or {}).get("result") if m else ("killed" if monitor_killed else "absent"),
            "monitor_trigger": (m or {}).get("trigger") if m else None,
            "monitor_exit_code": monitor_exit_code,
            "detection_ms": detection_ms, "stop_ms": stop_ms, "stop_from_event_ms": stop_from_event_ms,
            "release_ms": release_ms, "monitor_detect_ms": monitor_detect_ms,
            "stop_after_last_step_ms": w["stop_after_last_step_ms"],
            "chunks_submitted": w["chunks_submitted"], "chunks_after_stop": w["chunks_after_stop"],
            "buffer_mb": args.buffer_mb, "chunk_ms": args.chunk_ms, "lease_s": args.lease_s,
            "worker_pid": w["pid"],
        }
    finally:
        for proc in (worker, monitor):
            if proc is not None and proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        owner.reset()
        owner.close()
        shutil.rmtree(workdir, ignore_errors=True)


def aggregate(trials: list[dict], scenario: str, args: argparse.Namespace) -> dict:
    def collect(name: str) -> list[float]:
        return [t[name] for t in trials if t.get(name) is not None]

    summary = {
        "detection_ms": summarize(collect("detection_ms")),
        "stop_ms": summarize(collect("stop_ms")),
        "stop_from_event_ms": summarize(collect("stop_from_event_ms")),
        "release_ms": summarize(collect("release_ms")),
        "monitor_detect_ms": summarize(collect("monitor_detect_ms")),
        "stop_after_last_step_ms": summarize(collect("stop_after_last_step_ms")),
    }
    stopped = sum(1 for t in trials if t["worker_result"] == "stopped")
    checks = {
        "all_workers_stopped": stopped == len(trials),
        "chunks_after_stop_total": sum(t["chunks_after_stop"] for t in trials),
        "trials": len(trials),
        "stopped": stopped,
    }
    return {
        "harness": "E1 synthetic local-yield prototype (CPU buffer load, not GPU)",
        "scenario": scenario,
        "gpu_verified": False,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "config": {"trials": args.trials, "lease_s": args.lease_s, "renew_interval": args.renew_interval,
                   "trigger_at": args.trigger_at, "chunk_ms": args.chunk_ms, "buffer_mb": args.buffer_mb},
        "summary": summary,
        "checks": checks,
        "trials": trials,
        "note": ("CPU synthetic buffer only. Detection/stop/release describe this harness; "
                 "GPU memory return, game experience and Win10/Win11 matrices remain untested."),
    }


def to_markdown(report: dict) -> str:
    s = report["summary"]
    def row(label: str, key: str) -> str:
        x = s[key]
        if not x["n"]:
            return f"| {label} | 0 | - | - | - | - |"
        return f"| {label} | {x['n']} | {fmt(x['p50'], 2)} | {fmt(x['p95'], 2)} | {fmt(x['max'], 2)} | {fmt(x['mean'], 2)} |"
    lines = [
        f"# E1 synthetic harness report · {report['scenario']}",
        "",
        f"Trials: {report['checks']['trials']} · stopped: {report['checks']['stopped']} · "
        f"chunks after stop: {report['checks']['chunks_after_stop_total']} · GPU verified: no",
        "",
        "| metric | n | P50 ms | P95 ms | max ms | mean ms |",
        "|---|---:|---:|---:|---:|---:|",
        row("event detection (monitor)", "detection_ms"),
        row("stop after detected signal", "stop_ms"),
        row("stop after event/expiry", "stop_from_event_ms"),
        row("buffer released after event/expiry", "release_ms"),
        row("monitor detection after expiry", "monitor_detect_ms"),
        row("stop after last synthetic step", "stop_after_last_step_ms"),
        "",
        report["note"],
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=SCENARIOS, default="customer_arrival")
    parser.add_argument("--trials", type=int, default=30)
    parser.add_argument("--lease-s", type=float, default=1.5)
    parser.add_argument("--renew-interval", type=float, default=0.3)
    parser.add_argument("--trigger-at", type=float, default=0.6)
    parser.add_argument("--chunk-ms", type=float, default=10.0)
    parser.add_argument("--buffer-mb", type=int, default=32)
    parser.add_argument("--max-seconds", type=float, default=20.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be >= 1")

    trials = []
    for index in range(args.trials):
        trials.append(run_trial(index, args.scenario, args))
    report = aggregate(trials, args.scenario, args)
    markdown = to_markdown(report)
    print(markdown)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        args.out.with_suffix(".md").write_text(markdown, encoding="utf-8")
    if not report["checks"]["all_workers_stopped"] or report["checks"]["chunks_after_stop_total"] != 0:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
