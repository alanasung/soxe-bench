"""Fill the marked blocks of README.md from results/*.json and draw the figures."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from bench.study import MAIN, MARGIN, POLICIES, load_rows
from bench.windows import CASES
from soxe import model
from soxe.scenario import DEFAULT, FAULTS, run

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
INK, MUTED, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
plt.rcParams |= {"font.family": "sans-serif", "font.size": 9, "text.color": INK, "axes.labelcolor": MUTED,
                 "xtick.color": MUTED, "ytick.color": MUTED, "axes.edgecolor": AXIS, "axes.grid": True,
                 "grid.color": GRID, "grid.linewidth": 0.6, "axes.spines.top": False, "axes.spines.right": False,
                 "axes.axisbelow": True, "lines.linewidth": 2, "savefig.dpi": 160, "axes.titlesize": 10,
                 "axes.titlelocation": "left", "legend.frameon": False, "svg.hashsalt": "soxe"}


def read(name: str) -> dict:
    return json.loads((RESULTS / f"{name}.json").read_text())


def table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" if k == 0 else "---:" for k in range(len(head))) + "|"]
    return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def pct(cell: dict) -> str:
    return f"{100 * cell['safe'] / cell['runs']:.0f}"


def find(rows: list[dict], **want) -> dict:
    hits = [r for r in rows if all(r[k] == v for k, v in want.items())]
    assert len(hits) == 1, (want, len(hits))
    return hits[0]


def validation_block(v: dict) -> str:
    fits = v["polarisation"]
    rows = [[label, f"{f['slope_mean_abs_pct']:.1f} %", f"{f['slope_bias_pct']:+.1f} %",
             f"{f['voltage_at_0p1_rms_mv']:.1f} mV", f"{f['voltage_at_0p1_worst_mv']:.1f} mV"]
            for label, f in (("CSA 005 at 100 g/h (source of the three parameters)", fits["csa005_100gph_calibration"]),
                             ("CSA 005 at 30 to 80 g/h, 770 to 830 C (held out)", fits["csa005_other_flows_held_out"]),
                             ("CSA 003R cell 6, another stack, 35 to 80 g/h (held out)", fits["csa003r_held_out"]))]
    a = table(["Data", "Slope, mean abs. error", "Slope, bias", "Voltage at 0.1 A/cm2, rms", "worst"], rows)
    b = table(["Quantity", "Published", "Model", "Source"],
              [[r["name"], f"{r['published']:g} {r['unit']}", f"{r['model']:.4g}", r["source"]]
               for r in v["thresholds"] if not r["name"].startswith("Carbon potential")])
    w, p = v["warm_up"], v["warm_up"]["published"]
    heat = table(["Warm-up at 5 C/min", "Published", "Model"],
                 [["Peak heater power, top", f"{p['peak_top_w']} W", f"{w['peak_top_w']:.0f} W"],
                  ["Peak heater power, bottom", f"{p['peak_bottom_w']} W", f"{w['peak_bottom_w']:.0f} W"],
                  ["Cell-to-cell spread while heating", f"{p['spread_ramp_c']} C", f"{w['spread_ramp_c']:.0f} C"],
                  ["Spread at steady state (used to set one conductance)", f"{p['spread_steady_c']} C",
                   f"{w['spread_steady_c']:.0f} C"]])
    s = v["safe_boundary"]
    edge = table(["Flow, g/h", *[f"{r['flow']}" for r in s["rows"]]],
                 [["Published safe conversion, CSA 005", *[f"{r['published_pct']:.0f} %" for r in s["rows"]]],
                  ["Model", *[f"{r['model_pct']:.0f} %" for r in s["rows"]]]])
    c = v["coking_onset"]
    return "\n\n".join([a, b, edge, heat, (
        f"On a third data set the limit looks cautious. When one cell of CSA 003R first showed the slow voltage climb "
        f"of carbon formation, its terminal voltage was {c['least_excess_mv']:.0f} to {c['most_excess_mv']:.0f} mV "
        f"above the carbon potential.")])


def window_block(w: dict) -> str:
    rows = []
    for name, c in w["cases"].items():
        by = {r["conversion"]: r for r in c["rows"]}
        rows.append([name, f"{c['cathode_bar']:.3g}", *[f"{by[u]['zone_mv']:.0f}" for u in (0.3, 0.5, 0.75)],
                     f"{by[0.3]['max_a_cm2_100mv']:.3f}", f"{by[0.75]['max_a_cm2_100mv']:.3f}",
                     f"{c['boudouard_x']:.2f}", f"{c['crossing_v_760C']:.2f}"])
    return table(["Cathode gas, 800 C", "bar", "Zone at 30 %, mV", "50 %", "75 %", "Max A/cm2 at 30 %", "at 75 %",
                  "CO fraction where carbon forms anyway", "Flow-proof voltage, 760 C"], rows)


def sequence_block(s: dict) -> str:
    return table([f"Action at 2.4 A, then {s['wait_s']:.0f} s alone", "Carbon exposure, s", "Oxidation exposure, s"],
                 [[r["action"], f"{r['carbon_s']:.0f}", f"{r['oxidation_s']:.0f}"] for r in s["rows"]])


def margin_block(d: list[dict]) -> str:
    names = {"": "No fault", "voltage_low": "Taps 50 mV low", "current_low": "Current 40 % low",
             "link_drop": "Link lost for good"}
    margins = sorted({r["margin"] for r in d}, reverse=True)
    rows = []
    for fault, label in names.items():
        for p in MAIN:
            cells = [find(d, policy=p, fault=fault, margin=m) for m in margins]
            rows.append([label, p, *[pct(c) for c in cells]])
    oxygen = [["Oxygen per run, g (no fault)", "full",
               *[f"{find(d, policy='full', fault='', margin=m)['mean_o2_g']:.2f}" for m in margins]]]
    return table(["Condition", "Controller", *[f"{1e3 * m:.0f} mV" for m in margins]], rows + oxygen)


def fault_block(d: list[dict], sens: list[dict]) -> str:
    rows = []
    for fault, (label, unit, sizes) in FAULTS.items():
        for p in ("naive", "fixed, command", "full"):
            rows.append([f"{label} ({unit}: {', '.join(f'{s:g}' for s in sizes)})" if p == "naive" else "", p,
                         *[pct(find(d, policy=p, fault=fault, size=s)) for s in sizes]])
    total = []
    for p in ("naive", "fixed, command", "full"):
        mine = [r for r in d if r["policy"] == p]
        total.append([p, f"{100 * sum(r['safe'] for r in mine) / sum(r['runs'] for r in mine):.1f} %",
                      *[f"{100 * s['safe'] / s['runs']:.1f} %" for s in sens if s["policy"] == p
                        and (s["coke_s"], s["oxidise_s"]) != (DEFAULT.coke_s, DEFAULT.oxidise_s)],
                      f"{np.mean([r['mean_o2_g'] for r in mine]):.2f} g"])
    return (table(["Fault and its five sizes", "Controller", "1", "2", "3", "4", "5"], rows) + "\n\n"
            + table(["All faults and sizes pooled", "Safe (10 s, 30 s)", "Strict limits (1 s, 10 s)",
                     "Loose limits (60 s, 120 s)", "Oxygen per run"], total))


def ablation_block(d: list[dict]) -> str:
    faults = list(dict.fromkeys((r["fault"], r["size"]) for r in d))
    short = {"": "none", "voltage_low": "taps -100 mV", "current_low": "current -80 %", "temperature_high": "T +80 K",
             "link_drop": "link lost", "link_repeat": "link repeats", "link_delay": "20 s late",
             "host_stall": "100 s stall", "writes_lost": "writes lost", "gas_lost": "gas lost",
             "link_and_gas_lost": "link and gas lost"}
    return table(["Design", *[short[f] for f, _ in faults]],
                 [[p, *[pct(find(d, policy=p, fault=f, size=s)) for f, s in faults]]
                  for p in dict.fromkeys(r["policy"] for r in d)])


def descent_block(d: list[dict]) -> str:
    margins = sorted({r["margin"] for r in d}, reverse=True)
    rows = []
    for fault, label in (("", "Stays at 60 km"), ("pressure_rise", "Pressure rises to the 50 km value")):
        for p in ("fixed, command", "tracking", "full"):
            cells = [find(d, policy=p, fault=fault, margin=m) for m in margins]
            rows.append([label, p, *[f"{pct(c)} ({-c['median_excess_mv']:.0f} mV, {c['mean_o2_g']:.2f} g)"
                                     for c in cells]])
    return table(["Condition", "Controller", *[f"{1e3 * m:.0f} mV" for m in margins]], rows)


def follow_up_block(d: list[dict]) -> str:
    groups = {"No fault": [""], "Sensors lie": ["voltage_low", "current_low", "current_stuck_low", "temperature_high",
                                                 "flow_high", "pressure_low"],
              "Link and timing": ["link_drop", "link_repeat", "link_delay", "slow_clock", "host_stall"],
              "Supply ignores commands": ["writes_lost"], "Gas lost": ["gas_lost"],
              "Link and gas lost": ["link_and_gas_lost"]}
    policies = list(dict.fromkeys(r["policy"] for r in d))
    rows = []
    for label, faults in groups.items():
        row = [label]
        for p in policies:
            mine = [r for r in d if r["policy"] == p and r["fault"] in faults]
            row.append(f"{sum(r['safe'] for r in mine)} / {sum(r['runs'] for r in mine)}, "
                       f"{np.mean([r['mean_o2_g'] for r in mine]):.2f} g")
        rows.append(row)
    return table(["Safe runs, mean oxygen", *policies], rows)


# ---- figures ----
def figure_windows() -> None:
    cases = [("Mars, MOXIE compressor", BLUE), ("Venus 55 km, ambient", ORANGE), ("Venus 50 km, ambient", AQUA)]
    fig, ax = plt.subplots(figsize=(7, 3.8))
    u = np.linspace(0.05, 0.93, 200)
    for name, color in cases:
        s = CASES[name]
        x_in = s.x_fresh + s.recirc * u / (1 - s.recirc)
        carbon = np.array([s.coke_limit(a + b, s.p_cath_ref, model.T_REF) for a, b in zip(x_in, u, strict=True)])
        start = np.array([model.nernst_co2(a + b, s.p_anode, model.T_REF) if a + b < 1 else np.nan
                          for a, b in zip(x_in, u, strict=True)])
        ax.plot(100 * u, 1e3 * (carbon - start), color=color, label=name)
    ax.axhline(0, color=AXIS, lw=1)
    ax.axhline(100, color=MUTED, lw=1, ls=(0, (4, 3)))
    ax.text(6, 106, "margin used in MOXIE flight runs", color=MUTED, fontsize=8)
    ax.axvline(75, color=MUTED, lw=1, ls=(0, (4, 3)))
    ax.text(76, 330, "75 % goal\nof the Venus\nconcept", color=MUTED, fontsize=8, va="top")
    ax.set(xlabel="CO2 converted, %", ylabel="mV between oxygen and carbon limits", xlim=(5, 93), ylim=(-40, 350),
           title="Safe voltage zone at the cell outlet, 800 C")
    ax.legend(loc="lower left")
    fig.tight_layout()
    fig.savefig(RESULTS / "windows.png", metadata={"Software": None})
    plt.close(fig)


def figure_margin(d: list[dict]) -> None:
    titles = {"": "No fault", "voltage_low": "Voltage taps read 50 mV low", "current_low": "Current reads 40 % low",
              "link_drop": "Link lost for good"}
    styles = {"naive": (ORANGE, "o"), "fixed, command": (AQUA, "s"), "full": (BLUE, "D")}
    fig, axes = plt.subplots(1, 4, figsize=(10, 3.2), sharey=True)
    margins = sorted({r["margin"] for r in d})
    for ax, (fault, title) in zip(axes, titles.items(), strict=True):
        for p, (color, mark) in styles.items():
            cells = [find(d, policy=p, fault=fault, margin=m) for m in margins]
            y = np.array([c["safe"] / c["runs"] for c in cells])
            ax.fill_between(1e3 * np.array(margins), [100 * c["low"] for c in cells], [100 * c["high"] for c in cells],
                            color=color, alpha=0.12, lw=0)
            ax.plot(1e3 * np.array(margins), 100 * y, color=color, marker=mark, ms=5, mec="white", mew=1, label=p)
        ax.set(title=title, xlabel="margin, mV", ylim=(-4, 104), xlim=(104, -4))
    axes[0].set_ylabel("runs inside the window, %")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="lower center", ncol=3)
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    fig.savefig(RESULTS / "margin.png", metadata={"Software": None})
    plt.close(fig)


def figure_trace() -> None:
    """The seed whose naive link-loss run is the median of the study."""
    rows = [r for r in load_rows("margin") if r["policy"] == "naive" and r["fault"] == "link_drop"
            and r["margin"] == MARGIN]
    seed = int(sorted(rows, key=lambda r: r["excess_mv"])[len(rows) // 2]["seed"])
    fig, axes = plt.subplots(2, 1, figsize=(7, 4.6), sharex=True, height_ratios=(2, 1))
    lost: list[float] = []
    for p, color, label in (("naive", ORANGE, "naive, supply holds its current"),
                            ("full", BLUE, "full, device parks itself at 0.95 V")):
        t, over, amps = [], [], []

        def record(c, t=t, over=over, amps=amps):
            if c.misses and not lost:
                lost.append(c.dev.time)
            t.append(c.dev.time)
            over.append(1e3 * c.dev.sim_get("excess"))
            amps.append(c.dev.sim_get("current"))

        run(replace(POLICIES[p], margin=MARGIN), seed, "link_drop", 1000, trace=record)
        keep = np.array(t) > 8
        axes[0].plot(np.array(t)[keep], np.array(over)[keep], color=color, label=label)
        axes[1].plot(np.array(t)[keep], np.array(amps)[keep], color=color)
    axes[0].axhline(0, color=INK, lw=1)
    axes[0].text(10, 6, "carbon can form above this line", fontsize=8, color=MUTED)
    start = lost[0]
    for ax in axes:
        ax.axvline(start, color=MUTED, lw=1, ls=(0, (4, 3)))
    axes[1].text(start + 6, 0.2, "link lost, then the gas thins", fontsize=8, color=MUTED)
    axes[0].set(ylabel="worst cell against\ncarbon limit, mV", 
                title=f"Link lost for good, {1e3 * MARGIN:.0f} mV margin")
    axes[1].set(ylabel="current, A", xlabel="time, s", ylim=(0, None))
    axes[0].legend(loc="lower right")
    fig.align_ylabels()
    fig.tight_layout()
    fig.savefig(RESULTS / "trace.png", metadata={"Software": None})
    plt.close(fig)


def fill(text: str, name: str, body: str) -> str:
    pattern = rf"(<!-- {name}:begin -->\n).*?(<!-- {name}:end -->)"
    out, n = re.subn(pattern, lambda m: m.group(1) + body + "\n" + m.group(2), text, flags=re.S)
    assert n == 1, name
    return out


def blocks() -> dict[str, str]:
    study = read("study")
    return {"validation": validation_block(read("validation")), "windows": window_block(read("windows")),
            "sequence": sequence_block(read("sequence")), "margin": margin_block(study["margin"]),
            "faults": fault_block(study["faults"], study["sensitivity"]),
            "ablation": ablation_block(study["ablation"]), "descent": descent_block(study["descent"]),
            "follow_up": follow_up_block(study["follow_up"])}


if __name__ == "__main__":
    readme = ROOT / "README.md"
    text = readme.read_text()
    for name, body in blocks().items():
        text = fill(text, name, body)
    readme.write_text(text)
    figure_windows()
    figure_margin(read("study")["margin"])
    figure_trace()
