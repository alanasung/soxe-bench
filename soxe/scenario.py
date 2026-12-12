"""One simulated run: a random stack, a disturbance, at most one fault."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .controller import Controller, Policy, Schedule, plan_for
from .device import Device
from .model import MARS, Stack

END = 1e9
# name: (label, unit, magnitudes, severity grows with the number)
FAULTS: dict[str, tuple[str, str, list[float]]] = {
    "voltage_low": ("Both voltage taps read low", "mV per cell", [10, 25, 50, 100, 200]),
    "current_low": ("Current reads low", "% of reading", [5, 10, 20, 40, 80]),
    "current_stuck_low": ("Current reading stuck, offset low", "A", [0.0, 0.2, 0.5, 1.0, 2.0]),
    "temperature_high": ("All thermocouples read high", "K", [10, 20, 40, 60, 80]),
    "flow_high": ("Flow reads high", "% of reading", [10, 25, 50, 100, 200]),
    "pressure_low": ("Cathode pressure reads low", "% of reading", [10, 25, 50, 75, 90]),
    "link_drop": ("Link drops, then returns", "s", [1, 3, 10, 60, 1000]),
    "link_repeat": ("Link repeats old data", "s", [1, 3, 10, 60, 1000]),
    "link_delay": ("Data arrive late", "s", [0.5, 1, 2, 5, 20]),
    "slow_clock": ("Sample clock runs slow", "% slower", [10, 30, 50, 80, 95]),
    "host_stall": ("Control program stalls once", "s", [1, 3, 10, 30, 100]),
    "writes_lost": ("Supply ignores new commands", "s", [1, 3, 10, 60, 1000]),
    "gas_lost": ("Inlet gas lost", "% of flow", [60, 75, 90, 95, 100]),
}


@dataclass(frozen=True)
class Limits:
    """How long outside the window counts as a failed run. Assumed values."""

    coke_s: float = 10.0
    oxidise_s: float = 30.0


DEFAULT = Limits()


def inject(dev: Device, fault: str, size: float, t: float) -> tuple[float, float] | None:
    """Schedule a fault; returns (start, length) when the host itself stalls."""
    if fault == "voltage_low":
        for line in (0, 1):
            dev.sim_fault("AI_BIAS", t, END, -5e-3 * size, line)
    elif fault == "current_low":
        dev.sim_fault("AI_GAIN", t, END, 1 - size / 100, 2)
    elif fault == "current_stuck_low":
        dev.sim_fault("AI_STUCK", t, END, 0, 2)
        dev.sim_fault("AI_BIAS", t, END, -size, 2)
    elif fault == "temperature_high":
        for line in (3, 4, 5):
            dev.sim_fault("AI_BIAS", t, END, size, line)
    elif fault == "flow_high":
        dev.sim_fault("AI_GAIN", t, END, 1 + size / 100, 6)
    elif fault == "pressure_low":
        dev.sim_fault("AI_GAIN", t, END, 1 - size / 100, 7)
    elif fault == "link_and_gas_lost":
        dev.sim_fault("LINK_DROP", t, END)
    elif fault == "link_drop":
        dev.sim_fault("LINK_DROP", t, t + size)
    elif fault == "link_repeat":
        dev.sim_fault("LINK_REPEAT", t, t + size)
    elif fault == "link_delay":
        dev.sim_fault("LINK_DELAY", t, END, size)
    elif fault == "slow_clock":
        dev.sim_fault("CLOCK_RATE", t, END, 1 - size / 100)
    elif fault == "writes_lost":
        dev.sim_fault("AO_LOST", t, t + size, 0, 0)
    elif fault == "pressure_rise":  # not a fault but a change of ambient pressure
        dev.sim_fault("PRESSURE", t, END, size)
    elif fault == "host_stall":
        return t, size
    elif fault and fault != "gas_lost":
        raise ValueError(fault)
    return None


def random_stack(dev: Device, rng: np.random.Generator) -> None:
    """Spread the controller does not know about."""
    share = 1 + 0.02 * rng.standard_normal(10)
    share[rng.integers(10)] *= rng.uniform(0.8, 1.0)  # one starved cell
    share /= share.mean()
    values = {f"flow_cell_{k}": float(v) for k, v in enumerate(share)}
    values |= {f"asr_cell_{k}": float(1 + 0.02 * g) for k, g in enumerate(rng.standard_normal(10))}
    dev.sim_set(asr_ref=0.9922 * rng.uniform(0.90, 1.15), r_lead=rng.uniform(0.075, 0.225),
                recirc=rng.uniform(0.05, 0.07), p_cath_ref=rng.uniform(0.53, 0.60), **values)


def run(policy: Policy, seed: int, fault: str = "", size: float = 0.0, disturb: bool = True, trace=None,
        plan: Schedule | None = None, stack: Stack = MARS) -> dict:
    """Same seed, same stack, same disturbance and same fault time for every
    policy, so policies are compared run by run."""
    rng = np.random.default_rng(seed)
    with Device(seed) as dev:
        random_stack(dev, rng)
        if stack is not MARS:
            dev.sim_set(**{k: getattr(stack, k) for k in ("y_carbon", "molar_mass", "x_fresh", "p_cath_ref",
                                                          "p_cath_exp", "p_anode")})
        dev.sim_set(hot_start_k=1073.15, supply_cc=policy.supply == "current")
        t_fault = rng.uniform(240, 420)
        t_disturb = t_fault + rng.uniform(0, 10)
        density, heater = rng.uniform(0.5, 1.0), rng.uniform(0.7, 1.0)
        offsets = 1.5 * rng.standard_normal(3)
        for line, offset in zip((3, 4, 5), offsets, strict=True):
            dev.sim_fault("AI_BIAS", 0, END, float(offset), line)
        if fault in ("gas_lost", "link_and_gas_lost"):
            density, t_disturb = 1 - size / 100, t_fault
        if disturb:
            dev.sim_fault("DENSITY", t_disturb, END, density)
            dev.sim_fault("HEATER", t_disturb, END, heater)
        stall = inject(dev, fault, size, t_fault)
        heat = (dev.sim_get("heat_top"), dev.sim_get("heat_bottom"))
        ctl = Controller(dev, policy, plan or plan_for(policy.margin, stack), heat, stack)
        ctl.run(stall, trace)
        out = {k: dev.sim_get(k) for k in ("t_coke", "t_ox", "excess_max", "o2_g", "carbon_max")}
        out |= {"seed": seed, "trip": ctl.latched, "density": density, "events": [e for _, e in ctl.log][:8]}
        return out


def safe(result: dict, limits: Limits = DEFAULT) -> bool:
    return result["t_coke"] <= limits.coke_s and result["t_ox"] <= limits.oxidise_s
