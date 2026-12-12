"""Start-up, operation and shutdown of the stack through the driver ABI.

This plays the part a MATLAB program would play: it sees only what the driver
returns and never looks at the emulator's true state. `Policy` selects which
protections are present so that each one can be removed and scored.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, replace

import numpy as np

from .device import DaqError, Device, constant
from .model import MARS, Stack

CELLS = 10
PERIOD = 0.5  # s between control actions
SCANS = 5  # per control action, at 10 Hz
PARK_V = 0.95  # V per cell; see bench/windows.py for why this is safe at any flow
PARK_A = 0.8  # A, the same idea for a supply in current mode
LEAD = 0.15  # ohm, nominal
FLOW = 55.0  # g/h
TARGET_C = 800.0
COLD_K = 1068.15  # nominal temperature of the coldest cells
# line, lowest, highest, units per volt
INPUTS = {"v_top": (0, 0, 10, 1), "v_bottom": (1, 0, 10, 1), "current": (2, 0, 5, 0.5), "t_top": (3, 0, 1000, 100),
          "t_mid": (4, 0, 1000, 100), "t_bottom": (5, 0, 1000, 100), "flow": (6, 0, 100, 10),
          "p_cath": (7, 0, 2, 0.2), "x_co": (8, 0, 1, 0.1)}
OUTPUTS = {"supply": (0, 0, 14, 1.6), "flow": (1, 0, 80, 10), "heat_top": (2, 0, 87.5, 10),
           "heat_bottom": (3, 0, 87.5, 10)}

ERR_LINK, ERR_SESSION, ERR_WATCHDOG = (constant(f"ERR_{n}") for n in ("LINK", "SESSION", "WATCHDOG"))


@dataclass(frozen=True)
class Policy:
    supply: str = "voltage"  # what the supply itself holds between commands: "voltage" or "current"
    limit: str = "nernst"  # "nernst": from the carbon potential; "fixed": one number
    margin: float = 0.10  # V per cell below that limit
    act_on: str = "command"  # bound the voltage sent, or the voltage "measured"
    floor: bool = True  # also keep the voltage high enough to make CO
    newest: bool = True  # read the newest samples, not the oldest unread
    checks: bool = True  # cross-check the sensors against each other
    repeat_check: bool = True  # spot a link that repeats old data
    gas_check: bool = True  # park when the gas flow falls below 45 % of what was asked
    confirm: bool = True  # at shutdown, see the supply obey before taking the gas away
    trip: str = "park"  # "park" or "off"
    watchdog: str = "park"  # device-side: "park", "zero", "stop" or "none"
    watchdog_s: float = 2.0


NAIVE = Policy(supply="current", limit="fixed", act_on="measured", floor=False, newest=False, checks=False,
               repeat_check=False, gas_check=False, confirm=False, watchdog="none")
FULL = Policy()


@dataclass(frozen=True)
class Schedule:
    set_current: float = 2.4
    ramp_from: float = 60.0
    ramp_for: float = 120.0
    shutdown_at: float = 780.0
    end: float = 960.0


def plan_for(margin: float, stack: Stack = MARS) -> Schedule:
    """The published rule: as much current as keeps the expected cell voltage
    `margin` below the carbon potential, capped by the 4 A supply."""
    return Schedule(set_current=min(stack.max_current(FLOW, COLD_K, margin), 3.95))


class Controller:
    def __init__(self, dev: Device, policy: Policy, plan: Schedule, heat: tuple[float, float],
                 stack: Stack = MARS):
        self.dev, self.p, self.plan, self.heat0 = dev, policy, plan, heat
        self.model = stack
        # carbon potential at the planned operating point, frozen
        x_out = self.model.composition(plan.set_current, FLOW)[1]
        self.fixed = self.model.coke_limit(x_out, self.model.pressure(FLOW), COLD_K)
        self.cc = policy.supply == "current"
        self.park = PARK_A if self.cc else PARK_V * CELLS
        self.supply = 0.0
        self.sent = {"flow": 0.0, "heat": heat}
        self.latched = ""  # reason for a sensor trip, kept until shutdown
        self.paused_until = 0.0  # end of a recoverable pause
        self.misses = 0
        self.count: dict[str, int] = {}
        self.log: list[tuple[float, str]] = []
        self.kick = True
        self.park_since = 0.0
        self.build()

    # ---- driver plumbing ----
    def build(self) -> None:
        self.ai, self.ao = self.dev.task(), self.dev.task()
        for line, lo, hi, scale in INPUTS.values():
            self.ai.add_ai(line, lo, hi, scale)
        for line, lo, hi, scale in OUTPUTS.values():
            if line == 0 and self.cc:
                hi, scale = 4, 0.4
            self.ao.add_ao(line, lo, hi, scale)
        self.ai.clock(10, "CONTINUOUS", 100)
        if self.p.newest:
            self.ai.policy("NEWEST", overwrite=True)
        self.ai.start()
        if self.p.watchdog != "none":
            volts = {"park": [self.park / (0.4 if self.cc else 1.6), None, None, None], "zero": [0.0, None, None, None],
                     "stop": [0.0, 0.0, None, None]}[self.p.watchdog]
            self.dev.arm_watchdog(self.p.watchdog_s, volts)

    def recover(self, err: DaqError) -> None:
        """Get back to a running task after any driver error."""
        if err.code in (ERR_LINK, ERR_SESSION):
            try:
                self.dev.reconnect()
                self.build()
                self.note("reconnected")
            except DaqError:
                self.dev.sim_advance(PERIOD)  # nothing to do but wait
        elif err.name == "ERR_OVERRUN":
            self.ai.stop()
            self.ai.start()
            self.note("overrun")

    def note(self, text: str) -> None:
        self.log.append((self.dev.time, text))

    def read(self) -> dict[str, float] | None:
        try:
            scans = self.ai.read(SCANS, timeout=0.75)
            age = self.ai.status()["age"]
        except DaqError as err:
            self.misses += 1
            self.recover(err)
            return None
        self.misses = 0
        data = dict(zip(INPUTS, scans.mean(axis=0).tolist(), strict=True))
        data["age"] = age
        # converter noise always moves at least one of 45 readings
        data["repeat"] = float(np.ptp(scans, axis=0).max() == 0)
        return data

    def write(self, supply: float, flow: float, heat: tuple[float, float]) -> None:
        self.supply = min(max(supply, 0.0), 4.0 if self.cc else 14.0)
        try:
            self.ao.write(self.supply, flow, *heat)
            if self.kick and self.p.watchdog != "none":
                self.dev.kick()
            self.sent = {"flow": flow, "heat": heat}
        except DaqError as err:
            if err.code == ERR_WATCHDOG:
                self.dev.clear_watchdog()
                self.note("watchdog had expired")
                self.paused_until = self.dev.time + 10
                self.supply = self.park
            elif err.code not in (ERR_LINK, ERR_SESSION):
                raise

    # ---- protection ----
    def suspicious(self, m: dict[str, float]) -> str:
        """Name of the first check that has failed for long enough, or ''."""
        s = self.model
        kelvin = (m["t_top"] + m["t_mid"] + m["t_bottom"]) / 3 + 273.15
        volts = m["v_top"] + m["v_bottom"]
        bad = {}
        if self.p.repeat_check:
            bad["repeated data"] = (m["repeat"] > 0, 2)
        if self.p.newest:
            bad["old data"] = (m["age"] > 2.0, 1)
        if self.p.gas_check:
            bad["gas low"] = (m["flow"] < 0.45 * FLOW, 2)
        if self.p.checks:
            temps = (m["t_top"], m["t_mid"], m["t_bottom"])
            bad["temperatures disagree"] = (max(temps) - min(temps) > 25, 3)
            off = abs(m["current"] - self.supply_seen) > 0.25 if self.cc else abs(volts - self.supply_seen) > 0.5
            bad["supply ignores command"] = (off, 4)
            if m["flow"] > 15 and kelvin > 900:
                i = max(m["current"], 0.0)
                x_out = s.composition(i, m["flow"])[1]
                if x_out < 0.98:
                    expect = s.voltage(i, m["flow"], kelvin) + i * LEAD / CELLS
                    bad["voltage does not fit current"] = (i > 0.3 and abs(volts / CELLS - expect) > 0.07, 4)
                bad["exhaust does not fit current"] = (abs(m["x_co"] - x_out) > 0.12, 30)
        for name, (failed, needed) in bad.items():
            self.count[name] = self.count.get(name, 0) + 1 if failed else 0
            if self.count[name] >= needed:
                return name
        return ""

    def measured_cell(self, m: dict[str, float]) -> float:
        return (m["v_top"] + m["v_bottom"] - m["current"] * LEAD) / CELLS

    def cell_limit(self, m: dict[str, float]) -> float:
        s = self.model
        if self.p.limit == "fixed":
            return self.fixed - self.p.margin
        coldest = min(m["t_top"], m["t_mid"], m["t_bottom"]) + 273.15
        x_out = min(s.composition(max(m["current"], 0.0), max(m["flow"], 5.0))[1], 0.98)
        return s.coke_limit(x_out, max(m["p_cath"], 0.05), coldest) - self.p.margin

    def next_supply(self, m: dict[str, float], target: float) -> float:
        limit = self.cell_limit(m)
        if self.cc:  # hold the current; fold it back while the voltage is too high
            over = self.measured_cell(m) - limit
            return min(self.supply + (-5.0 * over if over > 0 else 0.03), target)
        want = self.supply + min(max(0.4 * (target - m["current"]), -0.3), 0.1)
        if self.p.act_on == "measured":
            want = min(want, self.supply + CELLS * (limit - self.measured_cell(m)))
        else:
            want = min(want, CELLS * limit + m["current"] * LEAD)
        return max(want, 0.90 * CELLS) if self.p.floor else want

    # ---- one control action ----
    def step(self) -> None:
        now, plan = self.dev.time, self.plan
        m = self.read()
        if m is None:
            if self.misses == 4 and self.p.newest and self.p.checks:
                self.note("no data")
                self.paused_until = now + 10
            if self.misses < 4 or not (self.p.newest and self.p.checks):
                if self.misses < 4 and self.p.watchdog != "none":
                    self.quiet_kick()
                return  # outputs stay as they are
        else:
            if self.model.p_cath_exp == 0:  # both sides open to ambient
                self.model = replace(self.model, p_anode=max(m["p_cath"], 0.05))
            if not self.latched and now > 10 and now < plan.shutdown_at:
                why = self.suspicious(m)
                if why in ("old data", "repeated data", "gas low"):
                    if now > self.paused_until:
                        self.note(why)
                    self.paused_until = now + 10
                elif why:
                    self.latched, self.park_since = why, now
                    self.note("trip: " + why)

        heat = self.heaters(m)
        self.supply_seen = self.supply
        if now >= plan.shutdown_at:
            self.shutdown(now, m)
        elif now < 3:
            self.write(0.0, FLOW, heat)  # gas first, current a moment later
        elif self.latched or now < self.paused_until:
            if self.latched and self.p.trip == "off":
                self.write(0.0, 0.0, heat)
            else:
                # A supply that does not follow the park command cannot be
                # fixed from here, so let the device's own watchdog take over.
                seen = 0.0 if m is None else m["current"] if self.cc else m["v_top"] + m["v_bottom"]
                if self.latched == "supply ignores command" and now - self.park_since > 3:
                    self.kick = abs(seen - self.park) < 0.5
                self.write(self.park, FLOW, self.heat0 if self.latched else heat)
            self.resume_at = now
        elif now < plan.ramp_from or m is None:
            self.write(self.park, FLOW, heat)
            self.resume_at = now
        else:
            ramp = min((now - self.resume_at) / plan.ramp_for, 1.0)
            target = 0.8 + (plan.set_current - 0.8) * ramp
            supply = self.next_supply(m, target)
            self.write(supply, FLOW, heat)

    resume_at = 0.0
    supply_seen = 0.0
    gas_off_at: float | None = None

    def quiet_kick(self) -> None:
        """A short gap in the data is not a reason for the device to act."""
        with contextlib.suppress(DaqError):
            self.dev.kick()

    def heaters(self, m: dict[str, float] | None) -> tuple[float, float]:
        if m is None:
            return self.sent["heat"]
        extra = 2.0 * (TARGET_C - (m["t_top"] + m["t_mid"] + m["t_bottom"]) / 3)
        return tuple(min(max(h + extra, 0.0), 87.5) for h in self.heat0)

    def obeys(self, m: dict[str, float] | None) -> bool:
        """Is the supply really at the park setting?"""
        if m is None:
            return False
        return abs(m["current"] - PARK_A) < 0.25 if self.cc else abs(m["v_top"] + m["v_bottom"] - self.park) < 0.5

    def shutdown(self, now: float, m: dict[str, float] | None) -> None:
        """Park, then ramp the gas down with the voltage still on: at a fixed
        voltage the current follows the gas, so the cathode never sees plain
        CO2 and never runs out of it. Voltage off last, heaters off.

        With `confirm`, the gas stays on until the supply is seen at the park
        setting. If it never gets there, stop kicking: the device's watchdog
        can still move it."""
        waited = now - self.plan.shutdown_at
        if self.gas_off_at is None:
            if not self.p.confirm or (waited > 5 and self.obeys(m)):
                self.gas_off_at = now + (30 if not self.p.confirm else 25)
            elif waited > 10 and self.kick:
                self.kick = False
                self.note("supply did not park")
        self.kick = self.kick or self.gas_off_at is not None
        elapsed = -1.0 if self.gas_off_at is None else now - self.gas_off_at
        flow = FLOW * min(max(1 - elapsed / 90, 0.0), 1.0)
        supply = self.park if elapsed < 110 else 0.0
        if self.cc:
            supply *= flow / FLOW
        self.write(supply, flow, self.sent["heat"] if elapsed < 0 and self.p.confirm else (0.0, 0.0))

    def run(self, stall: tuple[float, float] | None = None, trace=None) -> None:
        while self.dev.time < self.plan.end:
            if stall and self.dev.time >= stall[0]:
                self.dev.sim_advance(stall[1])
                stall = None
            before = self.dev.time
            self.step()
            if self.dev.time == before:
                self.dev.sim_advance(0.05)  # a failed call still costs time
            if trace:
                trace(self)
