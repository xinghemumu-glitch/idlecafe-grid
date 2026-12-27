"""E3 stage-trace report: compare contiguous layers, remote experts and local reference (#6).

Input JSONL record (one stage measurement per line, produced by your runtime harness):
  scope ("microbenchmark" | "full_model"), layout, variant, precision, nodes,
  stage, compute_ms, wait_ms, transfer_bytes, peak_mem_bytes
Optional: run_id, input_shape, output_shape, max_abs_error, correct.

Rows are always grouped by scope so a layer microbenchmark is never presented as
an end-to-end speed result.  This tool only aggregates; it does not run a model.
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

MIB = 2**20
GIB = 2**30
SCOPES = ("microbenchmark", "full_model")
REQUIRED = ("scope", "layout", "variant", "precision", "nodes", "stage",
            "compute_ms", "wait_ms", "transfer_bytes", "peak_mem_bytes")


def load_records(path: Path) -> list[dict[str, Any]]:
    records = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"line {number}: {exc}") from exc
        for key in REQUIRED:
            if key not in row:
                raise ValueError(f"line {number}: missing {key}")
        if row["scope"] not in SCOPES:
            raise ValueError(f"line {number}: scope must be one of {SCOPES}")
        for key in ("compute_ms", "wait_ms", "transfer_bytes", "peak_mem_bytes"):
            if not isinstance(row[key], (int, float)) or isinstance(row[key], bool) or row[key] < 0:
                raise ValueError(f"line {number}: {key} must be a non-negative number")
        records.append(row)
    return records


def build_report(records: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for row in records:
        key = (str(row["scope"]), str(row["layout"]), str(row["variant"]),
               str(row["precision"]), int(row["nodes"]))
        groups[key].append(row)
    result = []
    for key in sorted(groups):
        scope, layout, variant, precision, nodes = key
        rows = groups[key]
        compute = sum(float(r["compute_ms"]) for r in rows)
        wait = sum(float(r["wait_ms"]) for r in rows)
        errors = [float(r["max_abs_error"]) for r in rows if r.get("max_abs_error") is not None]
        judged = [r for r in rows if isinstance(r.get("correct"), bool)]
        result.append({
            "scope": scope, "layout": layout, "variant": variant, "precision": precision,
            "nodes": nodes, "stages": len(rows), "runs": sorted({str(r["run_id"]) for r in rows if r.get("run_id")}),
            "compute_ms_total": compute, "wait_ms_total": wait,
            "wait_share": (wait / (compute + wait)) if (compute + wait) > 0 else None,
            "transfer_mib": sum(float(r["transfer_bytes"]) for r in rows) / MIB,
            "peak_mem_gib": max(float(r["peak_mem_bytes"]) for r in rows) / GIB,
            "max_abs_error_max": max(errors) if errors else None,
            "correct": sum(1 for r in judged if r["correct"]),
            "correct_checked": len(judged),
        })
    return {"protocol": "docs/experiments.md v0.1 (E3)", "records": len(records), "groups": result}


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# E3 stage-trace report",
        "",
        f"Records: {report['records']}",
        "",
        "| scope | layout | variant | precision | nodes | stages | compute total ms | wait total ms | wait share | transfer MiB | peak mem GiB | max abs error | correct |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for g in report["groups"]:
        correct = f"{g['correct']}/{g['correct_checked']}" if g["correct_checked"] else "-"
        lines.append(
            f"| {g['scope']} | {g['layout']} | {g['variant']} | {g['precision']} | {g['nodes']} | {g['stages']} |"
            f" {g['compute_ms_total']:.2f} | {g['wait_ms_total']:.2f} | {g['wait_share'] if g['wait_share'] is None else round(g['wait_share'], 4)} |"
            f" {g['transfer_mib']:.3f} | {g['peak_mem_gib']:.3f} |"
            f" {g['max_abs_error_max'] if g['max_abs_error_max'] is not None else '-'} | {correct} |"
        )
    lines += ["", "Notes:",
              "- `microbenchmark` rows measure stage mechanics only and never imply end-to-end model speed.",
              "- `full_model` rows require a complete fixed instance and a same-precision reference before accuracy claims.",
              "- Accuracy tolerance must be registered before looking at results; this report only aggregates supplied values."]
    return "\n".join(lines) + "\n"


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, required=True, help="E3 stage trace JSONL")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--md-out", type=Path)
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any checked stage is incorrect")
    args = parser.parse_args()
    try:
        records = load_records(args.input)
    except (ValueError, OSError) as exc:
        print(f"e3_report error: {exc}", file=sys.stderr)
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
    if args.strict and any(g["correct_checked"] > g["correct"] for g in report["groups"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
