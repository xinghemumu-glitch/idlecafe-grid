"""Offline byte-budget screen for IdleCafe Grid. No probes or downloads."""

import argparse
import math
import re
from dataclasses import dataclass

GIB = 2**30
WEIGHTS = {
    "upstream": 510_296_712_944,
    "Q2_K": 334_819_290_272,
    "Q2_K_S": 298_014_272_672,
}


def positive(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or not 0 < number <= 1_000_000:
        raise ValueError("expected a finite positive value <= 1000000")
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


def estimate(groups: list[tuple[int, float]], size: int,
             uplink: float, desktop: float) -> Estimate:
    """Assume a single source and one perfectly divisible copy of all files."""
    count = sum(n for n, _ in groups)
    total = math.fsum(n * budget for n, budget in groups)
    largest = max(budget for _, budget in groups)
    gbps = min(uplink, count * desktop)
    return Estimate(total, total - largest, size / GIB, size * 8 / (gbps * 1e9))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", type=group, nargs="+", required=True,
                        metavar="COUNTxGiB", help="Usable per-device GiB after reserves")
    parser.add_argument("--uplink-gbps", type=positive, default=10.0)
    parser.add_argument("--desktop-gbps", type=positive, default=1.0)
    args = parser.parse_args()
    print("File-size screen only. No placement, runtime or failover guarantees.")
    print("All budgets and margins in GiB. Negative margins mean a shortfall.")
    for name, size in WEIGHTS.items():
        e = estimate(args.pool, size, args.uplink_gbps, args.desktop_gbps)
        print(f"{name:10} files={e.required:.2f}  budget={e.usable:.2f}  "
              f"margin={e.usable - e.required:+.2f}  "
              f"after_loss={e.after_loss:.2f}  "
              f"loss_margin={e.after_loss - e.required:+.2f}  "
              f"ideal_transfer_s>={math.floor(e.seconds)}")


if __name__ == "__main__":
    main()
