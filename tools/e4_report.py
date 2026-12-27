"""E4 report: summarize JSONL request records into protocol-v0.1 metrics and tier checks.

Input record (one JSON object per line, produced by your benchmark harness):
  request_id, variant, input_tokens, concurrency, status,
  ttft_ms, tokens_out, generation_ms, start_ms, end_ms
Optional: cache ("cold"|"warm"), round, model_revision, output_token_times_ms.

Only SUCCESS rows contribute latency, generation speed and output tokens.
Failures stay in the denominator of success_rate and in the status counts.
"""

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.stats import fmt, summarize  # noqa: E402

STATUSES = ("SUCCESS", "TIMEOUT", "CANCELLED", "INTERRUPTED", "REJECTED", "FAILED")
THRESHOLDS = {"ttft_p95_ms": 5000.0, "gen_speed_median_tps": 5.0, "success_rate": 0.99,
              "min_success_samples": 100}
INTERACTIVE_INPUT_TOKENS = 128
INTERACTIVE_CONCURRENCY = 1


def load_records(path: Path) -> list[dict[str, Any]]:
    records = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"line {number}: {exc}") from exc
        for key in ("request_id", "variant", "input_tokens", "concurrency", "status"):
            if key not in row:
                raise ValueError(f"line {number}: missing {key}")
        if row["status"] not in STATUSES:
            raise ValueError(f"line {number}: unknown status {row['status']!r}")
        records.append(row)
    return records


def generation_speed(row: dict[str, Any]) -> float | None:
    tokens, generation_ms = row.get("tokens_out"), row.get("generation_ms")
    if tokens is None or generation_ms is None or tokens < 2 or generation_ms <= 0:
        return None
    return (tokens - 1) * 1000.0 / generation_ms


def summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    status = Counter(row["status"] for row in rows)
    success = [row for row in rows if row["status"] == "SUCCESS"]
    ttfts = [row["ttft_ms"] for row in success if row.get("ttft_ms") is not None]
    speeds = [speed for row in success if (speed := generation_speed(row)) is not None]
    starts = [row["start_ms"] for row in rows if row.get("start_ms") is not None]
    ends = [row["end_ms"] for row in rows if row.get("end_ms") is not None]
    wall_ms = (max(ends) - min(starts)) if starts and ends and max(ends) > min(starts) else None
    output_tokens = sum(int(row.get("tokens_out") or 0) for row in success)
    ttft_summary, speed_summary = summarize(ttfts), summarize(speeds)
    return {
        "total": len(rows),
        "success": len(success),
        "status_counts": {name: status.get(name, 0) for name in STATUSES if status.get(name, 0)},
        "success_rate": len(success) / len(rows) if rows else None,
        "ttft_ms": ttft_summary,
        "gen_speed_tps": speed_summary,
        "wall_ms": wall_ms,
        "success_output_tokens": output_tokens,
        "effective_throughput_tps": (output_tokens / (wall_ms / 1000.0)) if wall_ms else None,
        "insufficient_latency_samples": len(ttfts) < THRESHOLDS["min_success_samples"],
    }


def tier_verdict(group: dict[str, Any], input_tokens: int, concurrency: int) -> dict[str, Any] | None:
    if input_tokens != INTERACTIVE_INPUT_TOKENS or concurrency != INTERACTIVE_CONCURRENCY:
        return None
    failures = []
    ttft_p95 = group["ttft_ms"]["p95"]
    speed_median = group["gen_speed_tps"]["p50"]
    if ttft_p95 is None or ttft_p95 > THRESHOLDS["ttft_p95_ms"]:
        failures.append("ttft_p95")
    if speed_median is None or speed_median < THRESHOLDS["gen_speed_median_tps"]:
        failures.append("gen_speed_median")
    if group["success_rate"] is None or group["success_rate"] < THRESHOLDS["success_rate"]:
        failures.append("success_rate")
    if failures:
        verdict = "FAIL"
    elif group["success"] < THRESHOLDS["min_success_samples"]:
        verdict = "INSUFFICIENT_SAMPLES"
    else:
        verdict = "PASS"
    return {"tier": "interactive", "verdict": verdict, "failed_checks": failures,
            "success_samples": group["success"], "thresholds": dict(THRESHOLDS)}


def build_report(records: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for row in records:
        key = (str(row["variant"]), int(row["input_tokens"]), int(row["concurrency"]),
               str(row.get("cache", "unspecified")))
        groups[key].append(row)
    result_groups = []
    for key in sorted(groups):
        variant, input_tokens, concurrency, cache = key
        group = summarize_group(groups[key])
        group.update({"variant": variant, "input_tokens": input_tokens,
                      "concurrency": concurrency, "cache": cache})
        verdict = tier_verdict(group, input_tokens, concurrency)
        if verdict is not None:
            group["tier"] = verdict
        result_groups.append(group)
    overall = summarize_group(records)
    return {
        "protocol": "docs/experiments.md v0.1 (E4)",
        "simulated_or_measured": "as supplied by caller; this tool only aggregates records",
        "revisions": sorted({str(r["model_revision"]) for r in records if r.get("model_revision")}),
        "records": len(records),
        "overall": overall,
        "groups": result_groups,
    }


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# E4 report (aggregated from supplied records)",
        "",
        f"Records: {report['records']} · revisions: {', '.join(report['revisions']) or 'unspecified'}",
        "",
        "| variant | input | conc | cache | total | success | failures | success rate | TTFT P50 ms | TTFT P95 ms | TTFT max ms | gen speed median TPS | gen speed P95 TPS | wall ms | effective TPS | tier |",
        "|---|---:|---:|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for g in report["groups"]:
        failures = ", ".join(f"{k}={v}" for k, v in g["status_counts"].items() if k != "SUCCESS") or "-"
        tier = g.get("tier")
        verdict = f"{tier['verdict']} ({', '.join(tier['failed_checks']) or 'all checks met'})" if tier else "-"
        lines.append(
            f"| {g['variant']} | {g['input_tokens']} | {g['concurrency']} | {g['cache']} | {g['total']} |"
            f" {g['success']} | {failures} | {fmt(g['success_rate'], 4)} | {fmt(g['ttft_ms']['p50'])} |"
            f" {fmt(g['ttft_ms']['p95'])} | {fmt(g['ttft_ms']['max'])} | {fmt(g['gen_speed_tps']['p50'], 2)} |"
            f" {fmt(g['gen_speed_tps']['p95'], 2)} | {fmt(g['wall_ms'])} |"
            f" {fmt(g['effective_throughput_tps'], 2)} | {verdict} |"
        )
    lines += ["", "Notes:",
              "- TTFT is counted from gateway acceptance, including queueing.",
              "- Generation speed uses the first-to-last valid token interval; <2 output tokens is not computable.",
              "- Effective throughput = unique successful output tokens / whole-group wall time, including queueing and failures.",
              "- A PASS verdict needs at least 100 successful samples in the 128-input, concurrency-1 group; fewer samples give INSUFFICIENT_SAMPLES.",
              "- Other input/concurrency groups have no tier verdict here; report their degradation separately."]
    return "\n".join(lines) + "\n"


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, required=True, help="E4 request records JSONL")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--md-out", type=Path)
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any interactive group is FAIL")
    args = parser.parse_args()
    try:
        records = load_records(args.input)
    except (ValueError, OSError) as exc:
        print(f"e4_report error: {exc}", file=sys.stderr)
        raise SystemExit(2)
    report = build_report(records)
    markdown = to_markdown(report)
    print(markdown)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(markdown, encoding="utf-8")
    if args.strict and any(g.get("tier", {}).get("verdict") == "FAIL" for g in report["groups"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
