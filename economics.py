"""Single-site monthly scenario calculator. All inputs are hypotheses."""
import argparse
import json
import math

DEFAULTS = dict(nodes=60, idle_hours_per_day=8.0, utilization=.35,
                days_per_month=30, price_per_gpu_hour=.8, platform_fee_rate=.15,
                incremental_power_w=180., cooling_factor=1.15, electricity_price=.85,
                wear_per_gpu_hour=.15, ops_labor_monthly=1500., bandwidth_monthly=500.,
                reserve_monthly=500., capex_total=20000., capex_amort_months=36,
                nodes_per_instance=40, cluster_tokens_per_second=30.,
                price_per_million_tokens=4.)
SCENARIOS = {"conservative": (.15, .40), "base": (.35, .8), "optimistic": (.60, 1.5)}


def ratio(a, b):
    return a / b if b > 0 else None


def calculate(scenario="base", **changes):
    u, price = SCENARIOS[scenario]
    p = dict(DEFAULTS, utilization=u, price_per_gpu_hour=price)
    for key, value in changes.items():
        if key not in p or not math.isfinite(value) or not 0 <= value <= 1e12:
            raise ValueError(key)
        if isinstance(DEFAULTS[key], int) and (not isinstance(value, int) or value < 1):
            raise ValueError(key)
        p[key] = value
    if (p["utilization"] > 1 or p["platform_fee_rate"] > 1
            or p["days_per_month"] > 31 or p["idle_hours_per_day"] > 24
            or p["cooling_factor"] < 1):
        raise ValueError("check rates, calendar and cooling factor")
    window = p["days_per_month"] * p["idle_hours_per_day"]
    capacity = p["nodes"] * window
    hours = capacity * p["utilization"]
    keep = 1 - p["platform_fee_rate"]
    kwh = p["incremental_power_w"] * p["cooling_factor"] / 1000
    variable = kwh * p["electricity_price"] + p["wear_per_gpu_hour"]
    fixed = (p["ops_labor_monthly"] + p["bandwidth_monthly"] + p["reserve_monthly"]
             + p["capex_total"] / p["capex_amort_months"])
    net = hours * keep * p["price_per_gpu_hour"]
    cost = hours * variable + fixed
    contribution = keep * p["price_per_gpu_hour"] - variable

    # Optimistic packing upper bound. Idle seats need not overlap in real life.
    group = p["nodes_per_instance"]
    instances = min(hours / group, window * (p["nodes"] // group))
    million = instances * 3600 * p["cluster_tokens_per_second"] / 1e6
    gross = million * p["price_per_million_tokens"]
    token_cost = fixed + instances * group * variable
    return dict(inputs=p, gpu_hours=hours, electricity_kwh=hours*kwh,
                fixed_cost=fixed, gpu_cost=cost, gpu_net=net, gpu_profit=net-cost,
                per_node=(net-cost)/p["nodes"], break_even_rate=ratio(fixed, capacity*contribution),
                break_even_price=ratio(cost, hours*keep), max_instance_hours=instances,
                million_tokens=million, token_gross=gross, token_cost=token_cost,
                token_profit=gross*keep-token_cost,
                break_even_tps=ratio(token_cost*1e6, instances*3600*keep*p["price_per_million_tokens"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS, default="base")
    parser.add_argument("--json", action="store_true")
    for field, default in DEFAULTS.items():
        parser.add_argument("--"+field.replace("_", "-"), type=type(default),
                            help=f"base: {default}", default=argparse.SUPPRESS)
    args = vars(parser.parse_args())
    as_json = args.pop("json")
    try:
        report = calculate(**args)
    except ValueError as exc:
        parser.error(str(exc))
    if as_json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print("Scenario only | CNY/month | rates as fractions | ideal packing")
        for name, number in report.items():
            if name != "inputs":
                print(f"{name:24}", "n/a" if number is None else f"{number:,.3f}")
