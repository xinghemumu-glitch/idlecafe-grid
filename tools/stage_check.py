"""Offline byte-budget screen for IdleCafe Grid. No probes or downloads."""

import argparse
import json
import math
from dataclasses import dataclass

if __package__:
    from .capacity import GIB, WEIGHTS, estimate, group, positive
else:
    from capacity import GIB, WEIGHTS, estimate, group, positive

# File counts from docs/evidence.md; average shard size is an approximation only.
SHARD_COUNTS = {
    "upstream": 48,
    "Q2_K": 6,
    "Q2_K_S": 6,
}


def nonnegative(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or not 0 <= number <= 1_000_000:
        raise ValueError("expected a finite non-negative value <= 1000000")
    return number


@dataclass(frozen=True)
class Placement:
    """Necessary-condition screen; never a placement or runtime guarantee."""

    variant: str
    required: float
    usable: float
    margin: float
    after_loss: float
    loss_margin: float
    ideal_transfer_s: float
    shard_count: int
    avg_shard_gib: float
    max_device_gib: float
    stage_gib: float
    fits_total: bool
    fits_stage: bool
    verdict: str
    note: str


def assess(groups: list[tuple[int, float]], size: int, uplink: float, desktop: float,
           variant: str, shard_count: int, stage_gib: float | None = None,
           overhead_gib: float = 0.0) -> Placement:
    """Check total budget and the largest indivisible stage against one device."""
    if overhead_gib < 0:
        raise ValueError("overhead_gib must be non-negative")
    effective = [(n, max(0.0, budget - overhead_gib)) for n, budget in groups]
    e = estimate(effective, size, uplink, desktop)
    avg_shard_gib = e.required / shard_count
    stage = avg_shard_gib if stage_gib is None else stage_gib
    if stage <= 0:
        raise ValueError("stage_gib must be positive")
    max_device = max(budget for _, budget in effective)
    fits_total = e.usable >= e.required
    fits_stage = max_device >= stage

    if not fits_total:
        verdict = "BUDGET_SHORTFALL"
        note = "total usable budget is smaller than total file bytes"
    elif not fits_stage:
        verdict = "STAGE_TOO_LARGE"
        note = ("total budget is sufficient, but no single device can hold "
                "one average shard or the declared indivisible stage")
    elif e.after_loss < e.required:
        verdict = "LOSS_SHORTFALL"
        note = "budget after losing the largest device is below total file bytes"
    else:
        verdict = "SCREEN_PASS"
        note = ("necessary byte conditions hold; actual shard sizes, runtime "
                "overhead, operator support and placement remain unverified")

    return Placement(
        variant=variant, required=e.required, usable=e.usable,
        margin=e.usable - e.required, after_loss=e.after_loss,
        loss_margin=e.after_loss - e.required,
        ideal_transfer_s=math.floor(e.seconds), shard_count=shard_count,
        avg_shard_gib=avg_shard_gib, max_device_gib=max_device,
        stage_gib=stage, fits_total=fits_total, fits_stage=fits_stage,
        verdict=verdict, note=note,
    )


def synthetic_counterexamples() -> list[tuple[str, list[tuple[int, float]], Placement]]:
    """Total budget suffices while an average shard does not fit on one card."""
    cases = [("Q2_K_S", [(60, 6.0)]), ("upstream", [(60, 9.0)])]
    return [(variant, groups,
             assess(groups, WEIGHTS[variant], 10, 1, variant, SHARD_COUNTS[variant]))
            for variant, groups in cases]


def _format_placement(p: Placement) -> str:
    return (f"{p.variant:10} verdict={p.verdict:15} "
            f"files={p.required:.2f}  budget={p.usable:.2f}  "
            f"margin={p.margin:+.2f}  loss_margin={p.loss_margin:+.2f}  "
            f"avg_shard~{p.avg_shard_gib:.2f}  stage={p.stage_gib:.2f}  "
            f"max_device={p.max_device_gib:.2f}  ideal_transfer_s>={p.ideal_transfer_s}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=group, nargs="+", required=True,
                        metavar="COUNTxGiB", help="Usable per-device GiB after reserves")
    parser.add_argument("--uplink-gbps", type=positive, default=10.0)
    parser.add_argument("--desktop-gbps", type=positive, default=1.0)
    parser.add_argument("--overhead-gib", type=nonnegative, default=0.0,
                        help="Additional per-device runtime/KV reserve to deduct")
    parser.add_argument("--stage-gib", type=positive, default=None,
                        help="Largest indivisible stage that must fit on one device")
    parser.add_argument("--variant", choices=sorted(WEIGHTS),
                        help="Restrict output to one model variant")
    parser.add_argument("--placement", action="store_true",
                        help="Print per-variant placement screen")
    parser.add_argument("--counterexample", action="store_true",
                        help="Print synthetic total-fits/stage-fails examples")
    parser.add_argument("--json", action="store_true",
                        help="Print machine-readable JSON assessments")
    args = parser.parse_args()

    variants = [args.variant] if args.variant else list(WEIGHTS)
    if not args.json:
        print("File-size screen only. No placement, runtime or failover guarantees.")
        print("All budgets and margins in GiB. Negative margins mean a shortfall.")
        for name in variants:
            size = WEIGHTS[name]
            e = estimate(args.pool, size, args.uplink_gbps, args.desktop_gbps)
            print(f"{name:10} files={e.required:.2f}  budget={e.usable:.2f}  "
                  f"margin={e.usable - e.required:+.2f}  "
                  f"after_loss={e.after_loss:.2f}  "
                  f"loss_margin={e.after_loss - e.required:+.2f}  "
                  f"ideal_transfer_s>={math.floor(e.seconds)}")

    placements = [assess(args.pool, WEIGHTS[name], args.uplink_gbps,
                         args.desktop_gbps, name, SHARD_COUNTS[name],
                         args.stage_gib, args.overhead_gib)
                  for name in variants]
    if args.json:
        print(json.dumps({"placements": [p.__dict__ for p in placements],
                          "counterexamples": [
                              {"variant": v, "pool": [f"{n}x{g}" for n, g in groups],
                               "verdict": p.verdict, "required": p.required,
                               "budget": p.usable, "avg_shard_gib": p.avg_shard_gib,
                               "max_device_gib": p.max_device_gib}
                              for v, groups, p in synthetic_counterexamples()]},
                         ensure_ascii=False, indent=2))
        return

    if args.placement or args.stage_gib is not None or args.overhead_gib:
        print("Placement screen (even-shard approximation; check real shard sizes):")
        for p in placements:
            print(_format_placement(p))
            print(f"           {p.note}")

    if args.counterexample:
        print("Synthetic counterexamples (Issue #2):")
        for variant, groups, p in synthetic_counterexamples():
            pool = " ".join(f"{n}x{g:g}" for n, g in groups)
            print(f"  --pool {pool} ({variant}): files={p.required:.2f} "
                  f"budget={p.usable:.2f} margin={p.margin:+.2f}, "
                  f"avg_shard~{p.avg_shard_gib:.2f} > max_device={p.max_device_gib:.2f} "
                  f"-> {p.verdict}")


if __name__ == "__main__":
    main()
