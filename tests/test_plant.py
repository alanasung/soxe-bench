"""The C emulator against the separately written Python model, conservation
laws, and published numbers."""

import math

import pytest

from bench.validate import polarisation, thresholds
from bench.windows import crossing_voltage
from soxe import model
from soxe.device import Device


def settle(dev, volts, flow, seconds=600, kelvin=model.T_REF, **params):
    dev.sim_set(hot_start_k=kelvin, r_lead=0.0, **params)
    out = dev.task()
    out.add_ao(0, 0, 16, 1.6)
    out.add_ao(1, 0, 100, 10)
    out.write(volts, flow)
    dev.sim_advance(seconds)


@pytest.mark.parametrize(("volts", "flow", "kelvin"), [(9.5, 55, 1073), (10.2, 55, 1020), (10.4, 30, 1073),
                                                       (10.5, 90, 1110)])
def test_c_and_python_models_agree(dev, volts, flow, kelvin):
    settle(dev, volts, flow, kelvin=kelvin)
    i = dev.sim_get("current")
    assert i > 0.5
    stack = model.Stack()
    x_in, x_out = stack.composition(i, flow)
    assert dev.sim_get("x_in") == pytest.approx(x_in, rel=2e-3)
    assert dev.sim_get("x_out_mean") == pytest.approx(x_out, rel=2e-3)
    # every cell has the same gas here, so the coldest has the highest voltage
    assert dev.sim_get("v_cell_max") == pytest.approx(stack.voltage(i, flow, dev.sim_get("t_cold")), abs=3e-4)


def test_carbon_balance_and_faraday(dev):
    settle(dev, 10.2, 55)
    i, flow = dev.sim_get("current"), dev.sim_get("flow")
    fresh = flow / 3600 / 43.4 * dev.sim_get("y_carbon")
    # CO leaving the system equals CO fed plus one per two electrons
    out = fresh * dev.sim_get("x_out_mean")
    made = fresh * dev.sim_get("x_fresh") + 10 * i / (2 * model.F)
    assert out == pytest.approx(made, rel=2e-3)
    before, charge = dev.sim_get("o2_g"), 0.0
    for _ in range(600):
        dev.sim_advance(1)
        charge += dev.sim_get("current")
    assert dev.sim_get("o2_g") - before == pytest.approx(charge * 10 * 31.998 / (4 * model.F), rel=1e-3)


def test_fixed_voltage_survives_loss_of_gas_but_fixed_current_does_not(dev):
    """Why the park state is a voltage: below the crossing voltage the reaction
    stops itself before carbon can form."""
    assert crossing_voltage(model.Stack(), model.T_REF - 40) > 1.05 > 0.95
    settle(dev, 9.5, 55)
    dev.sim_fault("DENSITY", dev.time, 1e9, 0.0)
    dev.sim_advance(900)
    assert dev.sim_get("flow") < 0.1
    assert dev.sim_get("t_coke") == 0
    with Device(1) as other:
        settle(other, 2 * 1.6 / 0.4 / 10, 55, supply_cc=1)  # 0.2 A
        assert other.sim_get("current") == pytest.approx(0.2, rel=1e-3)
        other.sim_fault("DENSITY", other.time, 1e9, 0.0)
        other.sim_advance(900)
        assert other.sim_get("t_coke") > 600


def test_gas_without_current_oxidises_nickel(dev):
    settle(dev, 9.5, 55)
    start = dev.sim_get("t_ox")
    assert start < 15
    with Device(2) as other:
        settle(other, 0.0, 55, seconds=100)
        assert other.sim_get("t_ox") > 80


def test_gas_rich_in_co_is_scored_without_any_current(dev):
    """Past the Boudouard point carbon forms from the gas itself."""
    dev.sim_set(p_anode=0.2)
    settle(dev, 0.0, 55, x_fresh=0.97)
    t, pressure = dev.sim_get("t_cold"), dev.sim_get("p_cath")
    x = dev.sim_get("x_out_mean")
    expect = (model.nernst_co2(x, 0.2, t)
              - model.nernst_carbon(x * dev.sim_get("y_carbon") * pressure, 0.2, t))
    assert dev.sim_get("current") == 0
    assert dev.sim_get("excess") == pytest.approx(expect, abs=1e-3)
    assert expect > 0 and dev.sim_get("t_coke") > 300


def test_janaf_free_energies():
    """NIST-JANAF formation free energies at 1000 and 1100 K, kJ/mol."""
    for t, co, co2 in ((1000, -200.275, -395.886), (1100, -209.075, -396.001)):
        assert model.e0_co2(t) == pytest.approx((co - co2) * 1e3 / (2 * model.F), abs=1.5e-3)
        assert model.e0_carbon(t) == pytest.approx(-co * 1e3 / (2 * model.F), abs=1.5e-3)


def test_potentials_cross_at_the_boudouard_fraction():
    for t in (1043.15, 1103.15):
        x = model.boudouard_x(0.9, t)
        assert model.nernst_co2(x, 0.5, t) == pytest.approx(model.nernst_carbon(0.9 * x, 0.5, t), abs=1e-9)


def test_published_numbers_not_used_to_build_the_model():
    fit = polarisation()
    assert fit["csa005_other_flows_held_out"]["voltage_at_0p1_rms_mv"] < 12
    assert fit["csa003r_held_out"]["voltage_at_0p1_rms_mv"] < 25
    rows = {r["name"]: r for r in thresholds()}
    assert rows["CO needed to keep Ni reduced, 800 C"]["model"] == pytest.approx(0.0055, rel=0.1)
    assert rows["Loss of that zone for -30 C"]["model"] == pytest.approx(0.027, abs=0.005)
    assert math.isclose(rows["O2 from ten cells at 2 A"]["model"], 6.0, rel_tol=0.01)
