"""Experiment record validation and statistical analysis (docs/experiments.md).

Pure standard library, offline. Implements the nearest-rank quantile rule
(P95 = ceil(0.95 * n)-th value in ascending order), small-sample warnings,
A/B/C comparison thresholds and heuristic privacy checks for result templates.

The 1% low FPS convention used here is explicit: sort frame times in ms, take
the mean of the slowest ceil(0.01 * n) frames and report 1000 / that mean.
Register this convention before a run; report it alongside the raw frame times.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Summary:
    n: int
    min: float
    p50: float
    p95: float
    p99: float
    max: float
    mean: float
    quantile: float
    at_quantile: float
    warning: str = ""

    def as_dict(self) -> dict[str, object]:
        return dict(self.__dict__)


def nearest_rank(values: list[float], q: float) -> float:
    """Nearest-rank quantile, 0 < q <= 1 (docs/experiments.md)."""
    if not values or not 0 < q <= 1:
        raise ValueError("expected non-empty values and 0 < q <= 1")
    clean = [float(v) for v in values]
    if any(not math.isfinite(v) or v < 0 for v in clean):
        raise ValueError("values must be finite and non-negative")
    ordered = sorted(clean)
    return ordered[math.ceil(q * len(ordered)) - 1]


def summarize(values: list[float], q: float = 0.95) -> Summary:
    clean = [float(v) for v in values]
    if any(not math.isfinite(v) or v < 0 for v in clean):
        raise ValueError("values must be finite and non-negative")
    warning = ("样本不足 100：尾延迟不作独立承诺，须附最大值与样本数"
               if len(clean) < 100 else "")
    return Summary(
        n=len(clean), min=min(clean), p50=nearest_rank(clean, 0.5),
        p95=nearest_rank(clean, 0.95), p99=nearest_rank(clean, 0.99),
        max=max(clean), mean=sum(clean) / len(clean),
        quantile=q, at_quantile=nearest_rank(clean, q), warning=warning,
    )


def one_percent_low_fps(frame_times_ms: list[float]) -> float:
    """Mean of the slowest ceil(0.01 * n) frame times, expressed as FPS."""
    clean = [float(v) for v in frame_times_ms]
    if not clean or any(not math.isfinite(v) or v <= 0 for v in clean):
        raise ValueError("frame times must be finite and positive")
    slowest = max(1, math.ceil(0.01 * len(clean)))
    worst = sorted(clean, reverse=True)[:slowest]
    return 1000.0 / (sum(worst) / len(worst))


def frame_summary(frame_times_ms: list[float]) -> dict[str, object]:
    s = summarize(frame_times_ms, q=0.99)
    result = s.as_dict()
    result["one_percent_low_fps"] = one_percent_low_fps(frame_times_ms)
    result["slowest_frames_used"] = max(1, math.ceil(0.01 * s.n))
    result["convention"] = "1000 / mean(slowest ceil(0.01*n) frame times in ms)"
    return result


def compare_groups(baseline: float, candidate: float,
                   threshold_pct: float = 5.0,
                   direction: str = "increase") -> dict[str, object]:
    """Compare against a baseline; direction is 'increase' or 'decrease'."""
    if direction not in ("increase", "decrease"):
        raise ValueError("direction must be increase or decrease")
    if baseline < 0 or candidate < 0 or threshold_pct <= 0:
        raise ValueError("baseline/candidate must be non-negative and threshold positive")
    delta = None if baseline == 0 else (candidate - baseline) / baseline * 100.0
    if delta is None:
        passed = False
    elif direction == "increase":
        passed = delta <= threshold_pct
    else:
        passed = -delta <= threshold_pct
    return {"baseline": baseline, "candidate": candidate,
            "delta_pct": delta, "threshold_pct": threshold_pct,
            "direction": direction, "within_threshold": passed}


@dataclass
class RecordCheck:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rows: list[dict[str, object]] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return dict(self.__dict__)


REQUIRED_HEADINGS = ("## 结论", "## 环境与复现", "## 数据")
PRIVACY_PATTERNS = [
    ("IPv4 地址", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("邮箱地址", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("疑似手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("疑似身份证号", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("疑似凭证字段", re.compile(r"(?:密钥|密码|API[_-]?KEY|token\s*=|secret\s*=)", re.I)),
]


def validate_record(text: str) -> RecordCheck:
    """Validate a filled docs/result-template.md copy without network access."""
    check = RecordCheck(ok=True)
    for heading in REQUIRED_HEADINGS:
        if heading not in text:
            check.errors.append(f"缺少章节：{heading}")

    for label, pattern in PRIVACY_PATTERNS:
        if pattern.search(text):
            check.warnings.append(f"疑似敏感信息（{label}），提交前请人工复核并脱敏")

    data_section = text.split("## 数据", 1)[1] if "## 数据" in text else ""
    table_lines = [line.strip() for line in data_section.splitlines()
                   if line.strip().startswith("|")]
    rows = []
    for line in table_lines:
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 8 or all(set(c) <= set("-: ") for c in cells):
            continue
        if cells[0] in ("指标与单位", "指标"):
            continue
        rows.append(cells)

    if not rows:
        check.errors.append("数据表中没有可解析的指标行")

    for idx, cells in enumerate(rows, 1):
        metric, group = cells[0], cells[1]
        try:
            n = int(cells[2])
            p50, p95, worst = float(cells[3]), float(cells[4]), float(cells[5])
            failures = int(cells[6])
        except ValueError:
            check.errors.append(f"第 {idx} 行数值格式无效：{metric}/{group}")
            continue
        if n < 1 or failures < 0 or min(p50, p95, worst) < 0:
            check.errors.append(f"第 {idx} 行存在负数或 n<1：{metric}/{group}")
            continue
        if not (p50 <= p95 <= worst):
            check.errors.append(f"第 {idx} 行分位数不满足 P50 <= P95 <= 最差：{metric}/{group}")
        if n < 100:
            check.warnings.append(f"{metric}/{group}：n={n} < 100，尾延迟不作独立承诺并附最大值")
        check.rows.append({"metric": metric, "group": group, "n": n,
                           "p50": p50, "p95": p95, "worst": worst,
                           "failures": failures, "note": cells[7]})
    check.ok = not check.errors
    return check


def csv_summary(path: str | Path, metric: str, group: str | None = None,
                q: float = 0.95, frame_times: bool = False) -> dict[str, dict[str, object]]:
    """Summarize a numeric column from a synthetic CSV, optionally by group."""
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or metric not in reader.fieldnames:
            raise ValueError(f"metric column {metric!r} not found")
        if group is not None and group not in reader.fieldnames:
            raise ValueError(f"group column {group!r} not found")
        buckets: dict[str, list[float]] = {}
        for row in reader:
            try:
                value = float(row[metric])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"invalid numeric value in column {metric!r}") from exc
            key = str(row[group]) if group else "all"
            buckets.setdefault(key, []).append(value)
    if not buckets:
        raise ValueError("CSV has no rows")
    return {key: (frame_summary(values) if frame_times else summarize(values, q).as_dict())
            for key, values in sorted(buckets.items())}


def demo() -> dict[str, object]:
    """Reproducible synthetic A/B/C frame-time comparison (not measured data)."""
    rng = random.Random(20261228)
    groups = {
        "A": [16.0 + rng.gauss(0, 1.2) for _ in range(300)],
        "B": [16.2 + rng.gauss(0, 1.2) for _ in range(300)],
        "C": [16.3 + rng.gauss(0, 1.2) for _ in range(300)],
    }
    frames = {k: frame_summary(v) for k, v in groups.items()}
    comparisons = {
        "B_vs_A_p99": compare_groups(float(frames["A"]["p99"]),
                                     float(frames["B"]["p99"]), 5.0, "increase"),
        "C_vs_A_p99": compare_groups(float(frames["A"]["p99"]),
                                     float(frames["C"]["p99"]), 5.0, "increase"),
        "C_vs_A_1pct_low": compare_groups(float(frames["A"]["one_percent_low_fps"]),
                                          float(frames["C"]["one_percent_low_fps"]),
                                          5.0, "decrease"),
    }
    return {"source": "synthetic demo, not measured", "frames": frames,
            "comparisons": comparisons}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-record", metavar="PATH",
                        help="validate a filled experiment result template")
    parser.add_argument("--csv", metavar="PATH", help="summarize a synthetic CSV")
    parser.add_argument("--metric", help="numeric CSV column name for --csv")
    parser.add_argument("--group", help="optional CSV group column name for --csv")
    parser.add_argument("--quantile", type=float, default=0.95)
    parser.add_argument("--frame-times", action="store_true",
                        help="also report 1% low FPS for --csv")
    parser.add_argument("--demo", action="store_true",
                        help="run reproducible synthetic A/B/C comparison")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    if args.check_record:
        result = validate_record(Path(args.check_record).read_text(encoding="utf-8"))
        if args.json:
            print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
        else:
            print("[PASS]" if result.ok else "[FAIL]", args.check_record)
            for error in result.errors:
                print(f"  ERROR: {error}")
            for warning in result.warnings:
                print(f"  WARN : {warning}")
            print(f"  parsed rows: {len(result.rows)}")
        if not result.ok:
            raise SystemExit(1)
        return

    if args.csv:
        if not args.metric:
            parser.error("--csv requires --metric")
        result = csv_summary(args.csv, args.metric, args.group, args.quantile, args.frame_times)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            for key, summary in result.items():
                print(f"{key}: n={summary['n']} p50={summary['p50']:.2f} "
                      f"p95={summary['p95']:.2f} p99={summary['p99']:.2f} max={summary['max']:.2f}")
                if summary["warning"]:
                    print(f"  WARN: {summary['warning']}")
        return

    output = demo()
    if args.json:
        print(json.dumps(output, ensure_ascii=False, indent=2))
    else:
        print("Synthetic A/B/C demo (not measured data):")
        for key, s in output["frames"].items():  # type: ignore[union-attr]
            print(f"  {key}: n={s['n']} P99={s['p99']:.2f} ms max={s['max']:.2f} ms "
                  f"1% low={s['one_percent_low_fps']:.1f} FPS")
        for key, c in output["comparisons"].items():  # type: ignore[union-attr]
            print(f"  {key}: delta={c['delta_pct']:+.2f}% "
                  f"threshold={c['threshold_pct']}% within={c['within_threshold']}")


if __name__ == "__main__":
    main()
