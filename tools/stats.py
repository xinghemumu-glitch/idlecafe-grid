"""Nearest-rank latency statistics shared by the E1/E4 reports (protocol v0.1)."""

import math
from typing import Iterable, Any


def nearest_rank(values: Iterable[float], percentile: float) -> float:
    """Return the value at rank ceil(p/100 * n) of the ascending sample."""
    data = sorted(float(v) for v in values)
    if not data:
        raise ValueError("empty sample")
    if not 0 < percentile <= 100:
        raise ValueError("percentile must be in (0, 100]")
    rank = max(1, math.ceil(percentile / 100.0 * len(data)))
    return data[rank - 1]


def summarize(values: Iterable[float]) -> dict[str, Any]:
    data = [float(v) for v in values]
    if not data:
        return {"n": 0, "min": None, "p50": None, "p95": None, "max": None, "mean": None}
    return {
        "n": len(data),
        "min": min(data),
        "p50": nearest_rank(data, 50),
        "p95": nearest_rank(data, 95),
        "max": max(data),
        "mean": math.fsum(data) / len(data),
    }


def fmt(value: Any, digits: int = 1) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)
