"""Steady-state stack model used by the controller and the validation.

Written separately from src/plant.c; tests/test_plant.py checks that the two
agree. Sources for the numbers are in README.md, "Parameters and sources".
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

F, R, ATM = 96485.33212, 8.31446262, 1.01325
T_REF = 1073.15


def e0_co2(t: float) -> float:
    return 1.4629 - 4.4924e-4 * t


def e0_carbon(t: float) -> float:
    return (1.118e5 + 88.5 * t) / (2 * F)


def nernst_co2(x: float, p_o2: float, t: float) -> float:
    """CO2 -> CO + 1/2 O2 at CO fraction x of the carbon gases; p_o2 in bar."""
    return e0_co2(t) + R * t / (2 * F) * (math.log(x / (1 - x)) + 0.5 * math.log(p_o2 / ATM))


def nernst_co2_mean(x0: float, x1: float, p_o2: float, t: float) -> float:
    if abs(x1 - x0) < 1e-6:
        return nernst_co2((x0 + x1) / 2, p_o2, t)

    def g(x: float) -> float:
        return sum(v * math.log(v) for v in (x, 1 - x) if v > 0)

    mean_log = (g(x1) - g(x0)) / (x1 - x0)
    return e0_co2(t) + R * t / (2 * F) * (mean_log + 0.5 * math.log(p_o2 / ATM))


def nernst_carbon(p_co: float, p_o2: float, t: float) -> float:
    """CO -> C + 1/2 O2; the voltage above which carbon can form."""
    return e0_carbon(t) + R * t / (2 * F) * (0.5 * math.log(p_o2 / ATM) - math.log(p_co / ATM))


def ni_oxidation_x(t: float) -> float:
    """CO / (CO + CO2) below which CO2 can oxidise nickel."""
    dmu = -470768 + 171.77 * t + 4 * F * e0_co2(t)
    return 1 / (1 + math.exp(dmu / (2 * R * t)))


def boudouard_x(p_carbon: float, t: float) -> float:
    """CO fraction at which the two potentials cross; p_carbon = p(CO) + p(CO2)."""
    k = math.exp((e0_carbon(t) - e0_co2(t)) * 2 * F / (R * t)) * ATM / p_carbon
    # x^2 / (1 - x) = k
    return (-k + math.sqrt(k * k + 4 * k)) / 2


@dataclass(frozen=True)
class Stack:
    asr_ref: float = 0.9922  # ohm cm2 at 800 C
    ea: float = 82557.0  # J/mol
    v_act: float = 0.0216  # V
    area: float = 22.74  # cm2
    cells: int = 10
    recirc: float = 0.06
    y_carbon: float = 0.951 + 5.8e-4
    molar_mass: float = 43.4
    x_fresh: float = 5.8e-4 / 0.951
    p_cath_ref: float = 0.56  # bar at 55 g/h
    p_cath_exp: float = 1.0  # 1: set by flow through a fixed restriction; 0: open to ambient
    p_anode: float = 0.5

    def asr(self, t: float) -> float:
        return self.asr_ref * math.exp(self.ea / R * (1 / t - 1 / T_REF))

    def carbon_flow(self, flow: float) -> float:
        """mol/s of CO + CO2 through one cell, recirculation included."""
        return flow / 3600 / self.molar_mass * self.y_carbon / (1 - self.recirc) / self.cells

    def composition(self, current: float, flow: float) -> tuple[float, float]:
        step = current / (2 * F) / self.carbon_flow(flow)
        x_in = self.x_fresh + self.recirc * step / (1 - self.recirc)
        return x_in, x_in + step

    def voltage(self, current: float, flow: float, t: float) -> float:
        """Cell voltage without leads. Not defined at or beyond full conversion."""
        x_in, x_out = self.composition(current, flow)
        return (nernst_co2_mean(x_in, min(x_out, 0.9999), self.p_anode, t) + self.v_act
                + current / self.area * self.asr(t))

    def coke_limit(self, x_out: float, p_cathode: float, t: float) -> float:
        return nernst_carbon(max(x_out, 1e-3) * self.y_carbon * p_cathode, self.p_anode, t)

    def pressure(self, flow: float) -> float:
        return self.p_cath_ref * (flow / 55) ** self.p_cath_exp

    def max_current(self, flow: float, t: float, margin: float = 0.0, p_cathode: float | None = None) -> float:
        """Largest current whose voltage stays margin below the carbon potential."""
        p = self.pressure(flow) if p_cathode is None else p_cathode
        x_fresh, _ = self.composition(0.0, flow)
        hi = (0.999 - x_fresh) * 2 * F * self.carbon_flow(flow) * (1 - self.recirc)
        lo = 0.0
        for _ in range(60):
            mid = (lo + hi) / 2
            x_out = self.composition(mid, flow)[1]
            ok = self.voltage(mid, flow, t) <= self.coke_limit(x_out, p, t) - margin
            lo, hi = (mid, hi) if ok else (lo, mid)
        return lo


MARS = Stack()
# 55 km: 0.4959 bar, 96.4 % CO2 and 3.41 % N2. Cathode and anode both open to
# ambient. CO in the fresh gas is a placeholder; recirculation sets the inlet.
VENUS_55KM = Stack(y_carbon=0.964, molar_mass=0.964 * 44.01 + 0.036 * 28.01, x_fresh=1e-5, p_cath_ref=0.4959,
                   p_cath_exp=0.0, p_anode=0.4959)
VENUS_60KM = replace(VENUS_55KM, p_cath_ref=0.2199, p_anode=0.2199)
VENUS_50KM = replace(VENUS_55KM, p_cath_ref=1.004, p_anode=1.004)
