"""What does each way of stopping the cell do to it? Writes results/sequence.json.

Nominal stack at 2.4 A and 55 g/h, then one action and 120 s of waiting. No
controller is involved, so these are the states a dead link leaves behind.
"""

from __future__ import annotations

import json
from pathlib import Path

from soxe import model
from soxe.device import Device

OUT = Path(__file__).resolve().parent.parent / "results" / "sequence.json"
WAIT = 120.0


def trial(name: str, mode: str, action: dict, gas_lost: float = 0.0) -> dict:
    """action gives the new supply and flow settings; None leaves one alone."""
    with Device(1) as dev:
        dev.sim_set(hot_start_k=model.T_REF, supply_cc=mode == "current")
        supply, flow = dev.task(), dev.task()
        supply.add_ao(0, 0, 4 if mode == "current" else 14, 0.4 if mode == "current" else 1.6)
        flow.add_ao(1, 0, 80, 10)
        volts = 10 * model.MARS.voltage(2.4, 55, model.T_REF) + 2.4 * 0.15
        flow.write(55)
        supply.write(2.4 if mode == "current" else volts)
        dev.sim_advance(120)
        before = dev.sim_get("t_coke"), dev.sim_get("t_ox")
        if gas_lost:
            dev.sim_fault("DENSITY", dev.time, 1e9, 1 - gas_lost)
        if action.get("supply") is not None:
            supply.write(action["supply"])
        if action.get("flow") is not None:
            flow.write(action["flow"])
        dev.sim_advance(WAIT)
        return {"action": name, "supply_mode": mode, "carbon_s": round(dev.sim_get("t_coke") - before[0], 1),
                "oxidation_s": round(dev.sim_get("t_ox") - before[1], 1), "x_out": round(dev.sim_get("x_out_mean"), 3)}


ROWS = [
    ("supply off, gas still on", "voltage", {"supply": 0.0}, 0),
    ("supply off and gas off together", "voltage", {"supply": 0.0, "flow": 0.0}, 0),
    ("gas off, supply holds its current", "current", {"flow": 0.0}, 0),
    ("gas off, supply holds its voltage", "voltage", {"flow": 0.0}, 0),
    ("gas off, supply at 0.95 V per cell", "voltage", {"supply": 9.5, "flow": 0.0}, 0),
    ("gas on, supply at 0.95 V per cell", "voltage", {"supply": 9.5}, 0),
    ("nothing done, inlet thins by half, current held", "current", {}, 0.5),
    ("nothing done, inlet thins by half, voltage held", "voltage", {}, 0.5),
]

if __name__ == "__main__":
    rows = [trial(*r) for r in ROWS]
    OUT.write_text(json.dumps({"wait_s": WAIT, "rows": rows}, indent=1) + "\n")
    for r in rows:
        print(f"{r['action']:<50} carbon {r['carbon_s']:>5} s  oxidation {r['oxidation_s']:>5} s  x_out {r['x_out']}")
