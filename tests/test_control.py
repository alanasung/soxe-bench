"""Closed loop through the driver. Seeds here are not used in the study."""

from dataclasses import replace

import pytest

from bench.study import MARGIN, POLICIES, jobs_for
from soxe.controller import FULL, NAIVE, PARK_V, plan_for
from soxe.scenario import FAULTS, run, safe

FULL60 = replace(FULL, margin=MARGIN)


def events(result):
    return " | ".join(result["events"])


def test_clean_run_makes_oxygen_and_never_trips():
    for seed in range(3):
        r = run(FULL60, seed)
        assert safe(r) and not r["trip"], r
        assert r["o2_g"] > 1.0
        assert r["t_coke"] == 0


def test_planned_current_follows_the_published_rule():
    """0.1 V below the carbon potential gives a current near the 2 A reference."""
    assert 2.0 < plan_for(0.10).set_current < 3.0
    assert plan_for(0.02).set_current > plan_for(0.10).set_current


@pytest.mark.parametrize(("fault", "size", "reason"), [
    ("voltage_low", 100, "supply ignores command"),
    ("current_low", 80, "voltage does not fit current"),
    ("temperature_high", 80, "voltage does not fit current"),
    ("flow_high", 50, "exhaust does not fit current"),
])
def test_lying_sensor_is_named_and_survived(fault, size, reason):
    r = run(FULL60, 1, fault, size)
    assert safe(r)
    assert r["trip"] == reason


@pytest.mark.parametrize(("fault", "size", "words"), [
    ("link_drop", 60, "watchdog had expired"),
    ("link_repeat", 60, "repeated data"),
    ("link_delay", 2, "old data"),
])
def test_link_faults_are_noticed(fault, size, words):
    r = run(FULL60, 1, fault, size)
    assert safe(r)
    assert words in events(r)


def test_link_lost_for_good_is_held_by_the_device_alone():
    seen = []
    r = run(FULL60, 2, "link_drop", 1000, trace=lambda c: seen.append(c.dev.sim_get("supply_v")))
    assert safe(r)
    assert seen[-1] == pytest.approx(10 * PARK_V)
    assert r["t_ox"] < 15


def test_naive_controller_cokes_when_the_link_dies_and_gas_thins():
    results = [run(replace(NAIVE, margin=MARGIN), s, "link_drop", 1000) for s in range(6)]
    assert any(r["t_coke"] > 60 for r in results)


def test_same_seed_same_result_whatever_ran_before():
    a = run(FULL60, 5, "host_stall", 30)
    run(NAIVE, 6)
    assert run(FULL60, 5, "host_stall", 30) == a


def test_study_covers_every_fault_with_paired_seeds():
    jobs = jobs_for("faults", 2)
    assert {j[3] for j in jobs} == set(FAULTS)
    by_policy = {p: {j[3:] for j in jobs if j[1] == p} for p in {j[1] for j in jobs}}
    assert len(by_policy) == 3 and set(by_policy) <= set(POLICIES)
    assert len({frozenset(v) for v in by_policy.values()}) == 1
    assert min(j[5] for j in jobs) >= 5000
