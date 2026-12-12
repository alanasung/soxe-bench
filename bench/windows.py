"""Operating window on Mars and in the Venus cloud layer; writes results/windows.json.

No simulation here, only the thermodynamics and resistance in soxe/model.py.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from soxe import model
from soxe.controller import PARK_V
from soxe.model import MARS, VENUS_50KM, VENUS_55KM, VENUS_60KM, Stack

OUT = Path(__file__).resolve().parent.parent / "results" / "windows.json"
# Ambient pressure in bar. Venus: Pioneer Venus sounder probe (Seiff et al. 1980,
# table served by NMSU). Mars: run FM OC9 of Hoffman et al. 2022.
CASES: dict[str, Stack] = {
    "Mars, MOXIE compressor": MARS,
    "Mars, no compressor": replace(MARS, p_cath_ref=0.00751, p_cath_exp=0.0, p_anode=0.00751),
    "Venus 60 km, ambient": VENUS_60KM,
    "Venus 55 km, ambient": VENUS_55KM,
    "Venus 50 km, ambient": VENUS_50KM,
}


def largest_density(stack: Stack, conversion: float, t: float, margin: float) -> float:
    """A/cm2 at which a cell sits margin below the carbon potential while
    converting this share of the CO2. Flow is whatever that takes."""
    x_in = stack.x_fresh + stack.recirc * conversion / (1 - stack.recirc)
    x_out = x_in + conversion
    spare = (stack.coke_limit(x_out, stack.p_cath_ref, t) - margin - stack.v_act
             - model.nernst_co2_mean(x_in, x_out, stack.p_anode, t))
    return max(spare / stack.asr(t), 0.0)


def floor_voltage(stack: Stack, t: float) -> float:
    """Lowest cell voltage whose recirculated CO still protects the nickel, 55 g/h."""
    step = (model.ni_oxidation_x(t) - stack.x_fresh) * (1 - stack.recirc) / stack.recirc
    return stack.voltage(step * 2 * model.F * stack.carbon_flow(55), 55, t)


def crossing_voltage(stack: Stack, t: float) -> float:
    """Below this a cell cannot form carbon at any flow, even none: CO2
    electrolysis stops before the gas is rich enough in CO."""
    x = model.boudouard_x(stack.y_carbon * stack.p_cath_ref, t)
    return model.nernst_co2(x, stack.p_anode, t)


def main() -> dict:
    t = model.T_REF
    out = {}
    for name, stack in CASES.items():
        rows = []
        for u in (0.30, 0.50, 0.75):
            x_in = stack.x_fresh + stack.recirc * u / (1 - stack.recirc)
            x_out = x_in + u
            carbon = stack.coke_limit(x_out, stack.p_cath_ref, t)
            start = model.nernst_co2(x_out, stack.p_anode, t)
            rows.append({"conversion": u, "co2_potential_outlet": start, "carbon_potential": carbon,
                         "zone_mv": 1e3 * (carbon - start),
                         "max_a_cm2": largest_density(stack, u, t, 0.0),
                         "max_a_cm2_60mv": largest_density(stack, u, t, 0.06),
                         "max_a_cm2_100mv": largest_density(stack, u, t, 0.10)})
        out[name] = {"cathode_bar": stack.p_cath_ref, "anode_bar": stack.p_anode, "co2_fraction": stack.y_carbon,
                     "boudouard_x": model.boudouard_x(stack.y_carbon * stack.p_cath_ref, t),
                     "crossing_v": crossing_voltage(stack, t), "crossing_v_760C": crossing_voltage(stack, t - 40),
                     "floor_v": floor_voltage(stack, t), "floor_v_760C": floor_voltage(stack, t - 40), "rows": rows}
    return {"temperature_c": 800, "park_v": PARK_V, "cases": out,
            "zone_change_per_pressure_doubling_mv": -1e3 * model.R * t / (2 * model.F) * 0.6931471805599453}


if __name__ == "__main__":
    data = main()
    OUT.write_text(json.dumps(data, indent=1) + "\n")
    for name, c in data["cases"].items():
        print(f"{name:<24} Boudouard x {c['boudouard_x']:.3f}  crossing {c['crossing_v']:.3f} V "
              f"({c['crossing_v_760C']:.3f} at 760 C)  floor {c['floor_v']:.3f} V")
        for r in c["rows"]:
            print(f"    {r['conversion']:.0%}  zone {r['zone_mv']:.0f} mV  max {r['max_a_cm2']:.3f}  "
                  f"60 mV {r['max_a_cm2_60mv']:.3f}  100 mV {r['max_a_cm2_100mv']:.3f} A/cm2")
