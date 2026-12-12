"""Compare the stack model with published MOXIE numbers; writes results/validation.json.

Only three numbers were taken from the same stack (CSA 005, 100 g/h): the
resistance at 800 C, its activation energy and the activation potential. Every
row marked "held out" is something the model was not given.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from soxe import model
from soxe.device import Device

OUT = Path(__file__).resolve().parent.parent / "results" / "validation.json"
P_LAB = 0.868 * model.ATM  # Meyen p. 81
# Meyen tables 24 and 25: (C, g/h, slope ohm cm2, 95 % half-width, intercept V)
CSA005 = [
    (770, 30, 2.2586, 0.0768, 0.8900), (770, 55, 1.9105, 0.0509, 0.8813), (770, 100, 1.5662, 0.5175, 0.8918),
    (790, 30, 2.0274, 0.0547, 0.8806), (790, 55, 1.6911, 0.0943, 0.8688), (790, 100, 1.5100, 0.0650, 0.8590),
    (800, 30, 1.9346, 0.0252, 0.8757), (800, 35, 1.7778, 0.0418, 0.8764), (800, 40, 1.7119, 0.0334, 0.8727),
    (800, 45, 1.6122, 0.0093, 0.8742), (800, 50, 1.6015, 0.0312, 0.8685), (800, 55, 1.5526, 0.0430, 0.8679),
    (800, 60, 1.5505, 0.0618, 0.8639), (800, 65, 1.4413, 0.0102, 0.8725), (800, 70, 1.4120, 0.0183, 0.8723),
    (800, 75, 1.3860, 0.0121, 0.8722), (800, 80, 1.3714, 0.0352, 0.8710), (800, 100, 1.2923, 0.0566, 0.8727),
    (810, 30, 1.8673, 0.0150, 0.8707), (810, 55, 1.4856, 0.0452, 0.8609), (810, 100, 1.3033, 0.0595, 0.8492),
    (830, 30, 1.7698, 0.0347, 0.8597), (830, 55, 1.2865, 0.0185, 0.8583), (830, 100, 1.1621, 0.0648, 0.8375),
]
# Meyen table 11, a different stack (CSA 003R cell 6), 800 C: (g/h, slope, intercept V)
CSA003R = [(35, 1.451, 0.874), (40, 1.445, 0.871), (45, 1.424, 0.867), (50, 1.383, 0.866), (55, 1.363, 0.867),
           (60, 1.351, 0.865), (65, 1.316, 0.865), (70, 1.301, 0.866), (75, 1.284, 0.864), (80, 1.244, 0.868)]
# Meyen table 7, right column: carbon potential against CO2 conversion at 800 C
CARBON = {0.30: 1.123, 0.40: 1.110, 0.50: 1.099, 0.60: 1.091, 0.70: 1.084}
# Meyen table 8: voltage of the failing cell at the first coking drift (g/h, conversion, V)
COKING = [(35, .70, 1.1605), (40, .58, 1.1866), (45, .52, 1.2068), (50, .50, 1.2286), (55, .48, 1.2689),
          (60, .44, 1.3334), (65, .42, 1.3336)]


def lab_stack(asr: float) -> model.Stack:
    """Ceramatec bench: 2 % CO in CO2, no recirculation, ambient pressure."""
    return model.Stack(asr_ref=asr, recirc=0.0, y_carbon=1.0, molar_mass=0.98 * 44.01 + 0.02 * 28.01,
                       x_fresh=0.02, p_anode=P_LAB)


def iv_fit(stack: model.Stack, flow: float, t: float, from_1a: bool) -> tuple[float, float]:
    """Straight-line fit over the published sweep, in steps of 2 % conversion,
    ending at 4 A or the carbon potential. CSA 005 data start near 1 A (Meyen
    fig. 41 and 107); CSA 003R started at 30 % conversion (p. 93)."""
    full = 0.98 * 2 * model.F * stack.carbon_flow(flow)
    amps = []
    for i in np.arange(1.0 if from_1a else 0.30 * full, 0.701 * full, 0.02 * full):
        x_out = stack.composition(i, flow)[1]
        if i > 4 or stack.voltage(i, flow, t) > stack.coke_limit(x_out, P_LAB, t):
            break
        amps.append(i)
    density = np.array(amps) / stack.area
    slope, intercept = np.polyfit(density, [stack.voltage(i, flow, t) for i in amps], 1)
    return float(slope), float(intercept)


def polarisation() -> dict:
    def score(rows, stack, from_1a=True):
        out = []
        for c, flow, slope, half, intercept in rows:
            s, v = iv_fit(stack, flow, c + 273.15, from_1a)
            out.append({"c": c, "flow": flow, "slope_pub": slope, "half_width": half, "slope": s,
                        "intercept_pub": intercept, "intercept": v})
        err = np.array([r["slope"] / r["slope_pub"] - 1 for r in out])
        dv = np.array([r["intercept"] - r["intercept_pub"] for r in out])
        # voltage at the middle of the sweep matters more than either fit term
        mid = np.array([(r["intercept"] - r["intercept_pub"]) + (r["slope"] - r["slope_pub"]) * 0.1 for r in out])
        return {"rows": out, "slope_mean_abs_pct": float(100 * np.abs(err).mean()),
                "slope_bias_pct": float(100 * err.mean()), "slope_worst_pct": float(100 * np.abs(err).max()),
                "intercept_rms_mv": float(1e3 * np.sqrt((dv**2).mean())),
                "voltage_at_0p1_rms_mv": float(1e3 * np.sqrt((mid**2).mean())),
                "voltage_at_0p1_worst_mv": float(1e3 * np.abs(mid).max())}

    stack = lab_stack(0.9922)
    calib = [r for r in CSA005 if r[1] == 100]
    held = [r for r in CSA005 if r[1] != 100]
    other = [(800, f, s, math.nan, v) for f, s, v in CSA003R]
    return {"csa005_100gph_calibration": score(calib, stack), "csa005_other_flows_held_out": score(held, stack),
            "csa003r_held_out": score(other, stack, from_1a=False)}


def thresholds() -> list[dict]:
    t = model.T_REF
    flight = model.Stack()
    rows = []

    def add(name, published, value, unit, source):
        rows.append({"name": name, "published": published, "model": round(value, 4), "unit": unit, "source": source})

    add("Boudouard crossing, 800 C, 0.868 atm", 0.87, model.boudouard_x(P_LAB, t), "CO fraction", "Meyen p. 83")
    add("Boudouard crossing, 770 C, 0.868 atm", 0.79, model.boudouard_x(P_LAB, t - 30), "CO fraction", "Meyen p. 83")
    add("CO needed to keep Ni reduced, 800 C", 0.0055, model.ni_oxidation_x(t), "CO fraction", "Meyen p. 79")
    need = model.ni_oxidation_x(t)
    x_out = (need - (1 - flight.recirc) * flight.x_fresh) / flight.recirc
    add("Least conversion that keeps the inlet reducing", 0.11, x_out - need, "conversion", "Meyen p. 115")
    add("O2 from ten cells at 2 A", 6.0, 2 * 10 * 31.998 / (4 * model.F) * 3600, "g/h", "Hoffman 2022")
    i, flow = 2.0, 55.0
    x_in, x_out = flight.composition(i, flow)

    def zone(temp):
        return (flight.coke_limit(x_out, flight.pressure(flow), temp)
                - model.nernst_co2(x_out, flight.p_anode, temp))

    add("Safe voltage zone at 55 g/h and 2 A", 0.170, zone(t), "V per cell", "Hoffman 2022")
    add("Loss of that zone for -30 C", 0.027, zone(t) - zone(t - 30), "V per cell", "Hoffman 2022")
    for u, v in CARBON.items():
        x = 0.02 + 0.98 * u
        add(f"Carbon potential at {u:.0%} conversion", v, model.nernst_carbon(x * P_LAB, P_LAB, t), "V",
            "Meyen table 7")
    return rows


def safe_boundary() -> dict:
    """Largest conversion before any cell passed the carbon potential on CSA 005
    at 800 C: published fit 71.16 - 0.4061 * flow percent (Meyen eq. 4.14). The
    sweep moved in 2 % steps, so up to 2 points of the gap is resolution."""
    stack, rows = lab_stack(0.9922), []
    for flow in (30, 40, 50, 60, 70, 80):
        i = min(stack.max_current(flow, model.T_REF, p_cathode=P_LAB), 4.0)
        rows.append({"flow": flow, "published_pct": 71.16 - 0.4061 * flow,
                     "model_pct": 100 * i / (0.98 * 2 * model.F * stack.carbon_flow(flow)),
                     "supply_limited": i == 4.0})
    return {"rows": rows, "mean_gap_points": float(np.mean([r["model_pct"] - r["published_pct"] for r in rows]))}


def coking_onset() -> dict:
    """The measured drift began well above the terminal-voltage limit."""
    rows = []
    for flow, u, volts in COKING:
        limit = model.nernst_carbon((0.02 + 0.98 * u) * P_LAB, P_LAB, model.T_REF)
        rows.append({"flow": flow, "conversion": u, "v_onset": volts, "carbon_potential": limit,
                     "excess_mv": 1e3 * (volts - limit)})
    excess = [r["excess_mv"] for r in rows]
    return {"rows": rows, "least_excess_mv": min(excess), "most_excess_mv": max(excess)}


def warm_up() -> dict:
    """5 C/min ramp as in Meyen fig. 69-71."""
    with Device() as dev:
        ao = dev.task()
        for line in (2, 3):
            ao.add_ao(line, 0, 87.5, 10.0)
        peak = [0.0, 0.0]
        spread = 0.0
        integral = [0.0, 0.0]
        while dev.time < 12000:
            ramp = min(25 + 5 * dev.time / 60, 800) + 273.15
            powers = []
            for k, where in enumerate(("t_top", "t_bottom")):
                err = ramp - dev.sim_get(where)
                trial = 10 * err + integral[k]
                power = min(max(trial, 0), 87.5)
                if power == trial:
                    integral[k] += 0.02 * err * 5
                powers.append(power)
            ao.write(*powers)
            dev.sim_advance(5)
            peak = [max(a, b) for a, b in zip(peak, powers, strict=True)]
            spread = max(spread, dev.sim_get("t_top") - dev.sim_get("t_cold"))
        ends = (dev.sim_get("t_top") + dev.sim_get("t_bottom")) / 2
        return {"peak_top_w": peak[0], "peak_bottom_w": peak[1], "spread_ramp_c": spread,
                "spread_steady_c": ends - dev.sim_get("t_cold"),
                "published": {"peak_top_w": 80, "peak_bottom_w": 60, "spread_ramp_c": 17, "spread_steady_c": 5}}


if __name__ == "__main__":
    data = {"polarisation": polarisation(), "thresholds": thresholds(), "safe_boundary": safe_boundary(),
            "coking_onset": coking_onset(),
            "warm_up": warm_up()}
    OUT.write_text(json.dumps(data, indent=1) + "\n")
    for name, part in data["polarisation"].items():
        print(name, {k: round(v, 2) for k, v in part.items() if k != "rows"})
    for row in data["thresholds"]:
        print(f"{row['name']:<48} published {row['published']:<8} model {row['model']:<8} {row['unit']}")
    print(data["safe_boundary"])
    print({k: v for k, v in data["coking_onset"].items() if k != "rows"})
    print(data["warm_up"])
