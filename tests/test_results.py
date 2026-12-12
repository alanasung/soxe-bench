"""What is committed in results/ and README.md must follow from the code."""

import json

import pytest

from bench import sequence, validate, windows
from bench.report import RESULTS, ROOT, blocks, fill
from bench.study import ABLATIONS, do, load_rows, summarise


def close(a, b, path=""):
    if isinstance(a, dict):
        assert a.keys() == b.keys(), path
        for k in a:
            close(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for k, (x, y) in enumerate(zip(a, b, strict=True)):
            close(x, y, f"{path}/{k}")
    elif isinstance(a, float):
        assert a == pytest.approx(b, rel=1e-3, abs=2e-3, nan_ok=True), path
    else:
        assert a == b, path


def committed(name):
    return json.loads((RESULTS / f"{name}.json").read_text())


def test_deterministic_results_reproduce():
    close(windows.main(), committed("windows"))
    close([sequence.trial(*r) for r in sequence.ROWS], committed("sequence")["rows"])
    v = committed("validation")
    close(validate.polarisation(), v["polarisation"])
    close(validate.thresholds(), v["thresholds"])


@pytest.mark.parametrize("part", ["margin", "faults", "ablation", "descent", "follow_up"])
def test_summary_follows_from_the_runs(part):
    rows = load_rows(part)
    close(json.loads(json.dumps(summarise(rows))), committed("study")[part])


@pytest.mark.parametrize("part", ["margin", "faults", "ablation", "descent", "follow_up"])
def test_sampled_runs_reproduce(part):
    rows = load_rows(part)
    for old in rows[:: len(rows) // 7]:
        new = do((part, old["policy"], old["margin"], old["fault"], old["size"], int(old["seed"])))
        assert new["trip"] == old["trip"], old
        assert new["excess_mv"] == pytest.approx(old["excess_mv"], abs=1.0), old
        assert new["t_coke"] == pytest.approx(old["t_coke"], abs=2.0), old
        assert new["o2_g"] == pytest.approx(old["o2_g"], rel=5e-3), old


def test_readme_tables_are_the_generated_ones():
    text = (ROOT / "README.md").read_text()
    for name, body in blocks().items():
        assert fill(text, name, body) == text, f"{name}: run make report"
    assert {r["policy"] for r in committed("study")["ablation"]} == set(ABLATIONS)
