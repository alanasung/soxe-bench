"""Fault-injection study. Writes results/runs_<part>.csv.gz and results/study.json.

    python bench/study.py [margin|faults|ablation|descent|follow_up|all] [--runs N]

Thresholds in soxe/controller.py and the 60 mV margin were chosen on seeds
1000-1015. The first four parts use seeds from 5000, the follow-up from 9000.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import math
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

import numpy as np

from soxe.controller import FULL, NAIVE, Policy
from soxe.model import MARS, VENUS_50KM, VENUS_60KM
from soxe.scenario import DEFAULT, FAULTS, Limits, run, safe

RESULTS = Path(__file__).resolve().parent.parent / "results"
FIRST_SEED = 5000
FOLLOW_UP_SHIFT = 4000
MARGIN = 0.06

PLAIN = Policy(limit="fixed", checks=False, repeat_check=False, newest=False, gas_check=False, confirm=False,
               watchdog="none")
POLICIES = {
    "naive": NAIVE,
    "fixed, measured": replace(PLAIN, act_on="measured"),
    "fixed, command": PLAIN,
    "tracking": replace(PLAIN, limit="nernst"),
    "full": FULL,
    # Put together after reading the first four parts, so it is scored only in
    # "follow_up", on stacks no earlier part has used.
    "lean": replace(FULL, limit="fixed", checks=False, repeat_check=False),
}
MAIN = ("naive", "fixed, measured", "fixed, command", "tracking", "full")
ABLATIONS = {
    "full": FULL,
    "fixed limit instead of tracking": replace(FULL, limit="fixed"),
    "limit acts on measured voltage": replace(FULL, act_on="measured"),
    "supply holds current, not voltage": replace(FULL, supply="current"),
    "supply holds current, no watchdog": replace(FULL, supply="current", watchdog="none"),
    "no sensor cross-checks": replace(FULL, checks=False),
    "no repeated-data check": replace(FULL, repeat_check=False),
    "no low-gas check": replace(FULL, gas_check=False),
    "shutdown without confirmation": replace(FULL, confirm=False),
    "reads oldest samples first": replace(FULL, newest=False),
    "no watchdog": replace(FULL, watchdog="none"),
    "watchdog: voltage off, gas on": replace(FULL, watchdog="zero"),
    "watchdog: voltage and gas off": replace(FULL, watchdog="stop"),
    "sensor trip: voltage and gas off": replace(FULL, trip="off"),
}
SEVERE = [("", 0), ("voltage_low", 100), ("current_low", 80), ("temperature_high", 80), ("link_drop", 1000),
          ("link_repeat", 1000), ("link_delay", 20), ("host_stall", 100), ("writes_lost", 1000), ("gas_lost", 100),
          ("link_and_gas_lost", 100)]


def jobs_for(part: str, runs: int, first: int = FIRST_SEED) -> list[tuple]:
    seeds = range(first, first + runs)
    if part == "margin":
        faults = [("", 0), ("voltage_low", 50), ("current_low", 40), ("link_drop", 1000)]
        return [(part, p, m, f, size, s) for p in MAIN for m in (0.10, 0.08, 0.06, 0.04, 0.02, 0.0)
                for f, size in faults for s in seeds]
    if part == "faults":
        return [(part, p, MARGIN, f, size, s) for p in ("naive", "fixed, command", "full")
                for f, (_, _, sizes) in FAULTS.items() for size in sizes for s in seeds]
    if part == "ablation":
        return [(part, p, MARGIN, f, size, s) for p in ABLATIONS for f, size in SEVERE for s in seeds]
    if part == "descent":  # plan made at 60 km; the pressure then rises to the 50 km value
        rise = VENUS_50KM.p_cath_ref / VENUS_60KM.p_cath_ref
        return [(part, p, m, f, size, s) for p in ("fixed, command", "tracking", "full")
                for m in (0.10, 0.08, 0.06, 0.04, 0.02) for f, size in (("", 0), ("pressure_rise", rise))
                for s in seeds]
    if part == "follow_up":
        faults = [("", 0), ("link_and_gas_lost", 100)] + [(f, x) for f, (_, _, sizes) in FAULTS.items() for x in sizes]
        return [(part, p, MARGIN, f, x, s + FOLLOW_UP_SHIFT) for p in ("fixed, command", "lean", "full")
                for f, x in faults for s in seeds]
    raise ValueError(part)


def do(job: tuple) -> dict:
    part, name, margin, fault, size, seed = job
    policy = replace((ABLATIONS if part == "ablation" else POLICIES)[name], margin=margin)
    r = run(policy, seed, fault, size, stack=VENUS_60KM if part == "descent" else MARS)
    return {"policy": name, "margin": margin, "fault": fault, "size": size, "seed": seed,
            "t_coke": round(r["t_coke"], 2), "t_ox": round(r["t_ox"], 2),
            "excess_mv": round(1e3 * r["excess_max"], 1), "o2_g": round(r["o2_g"], 4), "trip": r["trip"]}


def wilson(k: int, n: int) -> tuple[float, float]:
    z, p = 1.959964, k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (mid - half) / (1 + z * z / n), (mid + half) / (1 + z * z / n)


def summarise(rows: list[dict], limits: Limits = DEFAULT) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["policy"], r["margin"], r["fault"], r["size"]), []).append(r)
    out = []
    for (policy, margin, fault, size), g in groups.items():
        k, n = sum(safe(r, limits) for r in g), len(g)
        lo, hi = wilson(k, n)
        out.append({"policy": policy, "margin": margin, "fault": fault, "size": size, "runs": n, "safe": k,
                    "low": round(lo, 4), "high": round(hi, 4),
                    "coked": sum(r["t_coke"] > limits.coke_s for r in g),
                    "oxidised": sum(r["t_ox"] > limits.oxidise_s for r in g),
                    "median_excess_mv": round(float(np.median([r["excess_mv"] for r in g])), 1),
                    "mean_o2_g": round(float(np.mean([r["o2_g"] for r in g])), 3),
                    "sensor_trips": sum(r["trip"] != "" for r in g)})
    return out


def save_rows(part: str, rows: list[dict]) -> None:
    text = io.StringIO()
    w = csv.DictWriter(text, rows[0].keys(), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    (RESULTS / f"runs_{part}.csv.gz").write_bytes(gzip.compress(text.getvalue().encode(), mtime=0))


def load_rows(part: str) -> list[dict]:
    text = gzip.decompress((RESULTS / f"runs_{part}.csv.gz").read_bytes()).decode()
    keep = ("policy", "fault", "trip")
    return [{k: v if k in keep else float(v) for k, v in r.items()} for r in csv.DictReader(io.StringIO(text))]


def sensitivity(rows: list[dict]) -> list[dict]:
    """The time limits are assumed, so restate the fault sweep for others."""
    out = []
    for coke, ox in ((1, 10), (10, 30), (60, 120)):
        limits = Limits(coke, ox)
        for policy in dict.fromkeys(r["policy"] for r in rows):
            mine = [r for r in rows if r["policy"] == policy]
            out.append({"coke_s": coke, "oxidise_s": ox, "policy": policy, "runs": len(mine),
                        "safe": sum(safe(r, limits) for r in mine)})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("part", nargs="?", default="all")
    ap.add_argument("--runs", type=int, default=60)
    ap.add_argument("--dev", action="store_true", help="tuning seeds; prints, saves nothing")
    args = ap.parse_args()
    parts = ["margin", "faults", "ablation", "descent", "follow_up"] if args.part == "all" else [args.part]
    path = RESULTS / "study.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    for part in parts:
        jobs, t0 = jobs_for(part, args.runs, 1000 if args.dev else FIRST_SEED), time.time()
        with ProcessPoolExecutor(2) as pool:
            rows = list(pool.map(do, jobs, chunksize=16))
        if args.dev:
            for s in summarise(rows):
                print(s)
            continue
        save_rows(part, rows)
        data[part] = summarise(rows)
        if part == "faults":
            data["sensitivity"] = sensitivity(rows)
        print(f"{part}: {len(jobs)} runs in {time.time() - t0:.0f} s", flush=True)
        path.write_text(json.dumps(data, indent=1) + "\n")


if __name__ == "__main__":
    main()
