"""Offline byte-budget and layer-placement screen for IdleCafe Grid. No probes or downloads."""

import argparse
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

GIB = 2**30
WEIGHTS = {
    "upstream": 510_296_712_944,
    "Q2_K": 334_819_290_272,
    "Q2_K_S": 298_014_272_672,
}
MODES = ("contiguous", "splittable")


def positive(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or not 0 < number <= 1_000_000:
        raise ValueError("expected a finite positive value <= 1000000")
    return number


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise ValueError("expected a positive integer")
    return number


def group(value: str) -> tuple[int, float]:
    match = re.fullmatch(r"([1-9][0-9]{0,5})[xX]([0-9]+(?:[.][0-9]+)?)", value)
    if not match:
        raise ValueError("expected count x usable_GiB, e.g. 12x5.5")
    return int(match[1]), positive(match[2])


@dataclass(frozen=True)
class Estimate:
    usable: float
    after_loss: float
    required: float
    seconds: float
    lost: float = 0.0


@dataclass(frozen=True)
class Placement:
    """Result of laying a per-layer byte list onto one fixed pool of devices."""

    mode: str
    ok: bool
    reason: str | None
    device_bytes: tuple[int, ...]
    device_layers: tuple[tuple[int, int], ...]  # inclusive (first, last), (-1, -1) when unused
    leftover_bytes: tuple[int, ...]
    layer_count: int


def _expand(groups: Sequence[tuple[int, float]]) -> list[int]:
    budgets: list[int] = []
    for count, budget in groups:
        budgets.extend([int(budget * GIB)] * count)
    return budgets


def drop_largest(groups: Sequence[tuple[int, float]], n: int) -> list[tuple[int, float]]:
    """Return the pool after the n largest devices have left (ties keep earlier groups)."""
    if n < 0:
        raise ValueError("n must be >= 0")
    entries = [[count, budget] for count, budget in groups]
    for _ in range(n):
        live = [i for i, (count, _) in enumerate(entries) if count > 0]
        if not live:
            raise ValueError("cannot drop more devices than the pool contains")
        worst = max(live, key=lambda i: entries[i][1])
        entries[worst][0] -= 1
    return [(count, budget) for count, budget in entries if count > 0]


def estimate(groups: list[tuple[int, float]], size: int,
             uplink: float, desktop: float, lose_n: int = 1) -> Estimate:
    """Single-source byte screen with one perfectly divisible copy of all files.

    ``lose_n`` is how many devices are assumed to leave at once.  With the
    default of 1 this is the worst single-device loss; larger values model
    correlated loss such as one switch or one whole store going down.
    """
    if not math.isfinite(uplink) or uplink <= 0 or not math.isfinite(desktop) or desktop <= 0:
        raise ValueError("uplink and desktop rates must be finite and positive")
    count = sum(n for n, _ in groups)
    if count < 1:
        raise ValueError("pool must contain at least one device")
    if lose_n < 0 or lose_n > count:
        raise ValueError("lose_n must satisfy 0 <= lose_n <= device count")
    total = math.fsum(n * budget for n, budget in groups)
    largest = max(budget for _, budget in groups)
    gbps = min(uplink, count * desktop)
    lost_budgets = sorted((budget for n, budget in groups for _ in range(n)), reverse=True)[:lose_n]
    lost = math.fsum(lost_budgets)
    after_loss = total - lost if lose_n else total
    # Keep the historical expression for the default case so callers comparing
    # to the v0.1 output see identical numbers.
    if lose_n == 1:
        after_loss = total - largest
    return Estimate(total, after_loss, size / GIB, size * 8 / (gbps * 1e9), lost)


def uniform_layer_bytes(size: int, layers: int) -> list[int]:
    """Approximate ``layers`` equal layers.  Not a substitute for real per-layer metadata."""
    if layers < 1:
        raise ValueError("layers must be >= 1")
    if size < layers or size <= 0:
        raise ValueError("size must be a positive integer >= layers")
    base, remainder = divmod(size, layers)
    return [base + (1 if i < remainder else 0) for i in range(layers)]


def load_layer_bytes(path: str | Path) -> list[int]:
    """Read a JSON array of positive per-layer byte sizes, ordered from first to last layer."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("layer-bytes file must contain a non-empty JSON array")
    if any(isinstance(item, bool) or not isinstance(item, int) or item <= 0 for item in data):
        raise ValueError("every layer size must be a positive integer (bytes)")
    return data


def place_layers(groups: Sequence[tuple[int, float]], layer_bytes: Sequence[int],
                 mode: str = "contiguous") -> Placement:
    """Check whether a fixed ordered layer list fits a fixed pool of devices.

    ``contiguous``: each layer wholly on one device and every device holds one
    contiguous run of layers (greedy next-fit in layer order).
    ``splittable``: a layer may be cut across consecutive devices at byte
    boundaries.  Neither mode models runtime activation or KV memory.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not layer_bytes or any(isinstance(b, bool) or not isinstance(b, int) or b <= 0 for b in layer_bytes):
        raise ValueError("layer_bytes must be a non-empty sequence of positive integers")
    budgets = _expand(groups)
    if not budgets:
        raise ValueError("pool must contain at least one device")
    n = len(budgets)
    used = [0] * n
    first = [-1] * n
    last = [-1] * n
    layers = len(layer_bytes)

    def result(ok: bool, reason: str | None) -> Placement:
        return Placement(
            mode, ok, reason, tuple(used),
            tuple((first[i], last[i]) for i in range(n)),
            tuple(budgets[i] - used[i] for i in range(n)),
            layers,
        )

    total = sum(layer_bytes)
    capacity = sum(budgets)
    if total > capacity:
        return result(False, f"total shortfall {total - capacity} bytes")

    if mode == "contiguous":
        device = 0
        remaining = budgets[0]
        for index, size in enumerate(layer_bytes):
            while device < n and remaining < size:
                device += 1
                if device < n:
                    remaining = budgets[device]
            if device >= n:
                return result(False, f"layer {index} ({size} bytes) does not fit the remaining devices")
            used[device] += size
            remaining -= size
            if first[device] < 0:
                first[device] = index
            last[device] = index
        return result(True, None)

    device = 0
    remaining = budgets[0]
    for index, size in enumerate(layer_bytes):
        need = size
        while need > 0:
            if device >= n:
                return result(False, f"ran out of devices inside layer {index}")
            take = min(need, remaining)
            used[device] += take
            remaining -= take
            need -= take
            if first[device] < 0:
                first[device] = index
            last[device] = index
            if remaining == 0:
                device += 1
                if device < n:
                    remaining = budgets[device]
    return result(True, None)


def _placement_json(p: Placement | None) -> dict | None:
    if p is None:
        return None
    return {
        "mode": p.mode,
        "ok": p.ok,
        "reason": p.reason,
        "layer_count": p.layer_count,
        "device_bytes": list(p.device_bytes),
        "device_layers": [list(pair) for pair in p.device_layers],
        "leftover_bytes": list(p.leftover_bytes),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=group, nargs="+", required=True,
                        metavar="COUNTxGiB", help="Usable per-device GiB after reserves")
    parser.add_argument("--uplink-gbps", type=positive, default=10.0)
    parser.add_argument("--desktop-gbps", type=positive, default=1.0)
    parser.add_argument("--lose-n", type=positive_int, default=1,
                        help="How many of the largest devices leave at once (default 1)")
    parser.add_argument("--layers", type=positive_int, default=None,
                        help="Run a placement screen using this many equal (approximate) layers")
    parser.add_argument("--layer-bytes", type=Path, default=None,
                        help="JSON array of real per-layer byte sizes; requires --variant")
    parser.add_argument("--variant", choices=sorted(WEIGHTS), default=None,
                        help="Variant that --layer-bytes describes")
    parser.add_argument("--placement", choices=MODES, default="contiguous")
    parser.add_argument("--json", action="store_true", help="Emit one machine-readable JSON document")
    args = parser.parse_args()

    if args.layer_bytes is not None and args.variant is None:
        parser.error("--layer-bytes requires --variant")
    if args.variant is not None and args.layers is not None and args.layer_bytes is not None:
        parser.error("use either --layers or --layer-bytes, not both")
    if args.variant is not None and args.layers is None and args.layer_bytes is None:
        parser.error("--variant only narrows --layer-bytes; it does nothing on its own")

    device_count = sum(n for n, _ in args.pool)
    if args.lose_n > device_count:
        parser.error(f"--lose-n must not exceed the device count ({device_count})")

    explicit = load_layer_bytes(args.layer_bytes) if args.layer_bytes is not None else None
    reduced = drop_largest(args.pool, args.lose_n)

    if not args.json:
        print("File-size screen only. No placement, runtime or failover guarantees.")
        print("All budgets and margins in GiB. Negative margins mean a shortfall.")

    document: dict = {
        "pool": [list(item) for item in args.pool],
        "uplink_gbps": args.uplink_gbps,
        "desktop_gbps": args.desktop_gbps,
        "lose_n": args.lose_n,
        "variants": {},
    }

    for name, size in WEIGHTS.items():
        e = estimate(args.pool, size, args.uplink_gbps, args.desktop_gbps, args.lose_n)
        entry: dict = {
            "files_gib": e.required,
            "budget_gib": e.usable,
            "margin_gib": e.usable - e.required,
            "lost_gib": e.lost,
            "after_loss_gib": e.after_loss,
            "loss_margin_gib": e.after_loss - e.required,
            "ideal_transfer_s": math.floor(e.seconds),
            "placement": None,
            "placement_after_loss": None,
            "placement_note": None,
        }
        if not args.json:
            print(f"{name:10} files={e.required:.2f}  budget={e.usable:.2f}  "
                  f"margin={e.usable - e.required:+.2f}  "
                  f"after_loss={e.after_loss:.2f}  "
                  f"loss_margin={e.after_loss - e.required:+.2f}  "
                  f"ideal_transfer_s>={math.floor(e.seconds)}")

        layer_list: list[int] | None = None
        if explicit is not None and name == args.variant:
            layer_list = explicit
            entry["placement_note"] = "explicit per-layer byte list"
        elif explicit is None and args.layers is not None:
            layer_list = uniform_layer_bytes(size, args.layers)
            entry["placement_note"] = "uniform layers: approximation, not real per-layer metadata"
        if layer_list is not None:
            whole = place_layers(args.pool, layer_list, args.placement)
            entry["placement"] = _placement_json(whole)
            if not args.json:
                if whole.ok:
                    busiest = max(whole.device_bytes) if whole.device_bytes else 0
                    print(f"placement[{name}] {args.placement} OK layers={whole.layer_count} "
                          f"devices={len(whole.device_bytes)} busiest_device_gib={busiest / GIB:.2f}")
                else:
                    print(f"placement[{name}] {args.placement} FAIL reason={whole.reason}")
            if reduced:
                after = place_layers(reduced, layer_list, args.placement)
                entry["placement_after_loss"] = _placement_json(after)
                if not args.json:
                    if after.ok:
                        print(f"placement_after_loss[{name}] {args.placement} OK "
                              f"devices={len(after.device_bytes)}")
                    else:
                        print(f"placement_after_loss[{name}] {args.placement} FAIL reason={after.reason}")
        document["variants"][name] = entry

    if args.json:
        print(json.dumps(document, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
