"""Sweep / Monte Carlo expansion (fan-out)."""

import numpy as np
import pytest

from bskcloud.scenarios.sweeps import (
    SweepExpansionError, SweepRequest, expand_sweep, get_path, run_seed, set_path,
)

ORBIT = {"template": "orbit", "simulation": {"duration_s": 100, "step_s": 10, "log_interval_s": 10}}


def grid(params, base=ORBIT):
    return SweepRequest.model_validate({"kind": "grid", "base": base, "parameters": params})


def mc(n, dispersions, seed=1, base=ORBIT):
    return SweepRequest.model_validate({"kind": "monte_carlo", "base": base, "num_runs": n,
                                        "dispersions": dispersions, "seed": seed})


def test_grid_is_cartesian_product():
    req = grid([{"path": "orbit.inc_deg", "values": [10, 20, 30]},
                {"path": "orbit.ecc", "start": 0.0, "stop": 0.01, "num": 4}])
    assert req.total_runs == 12
    runs = expand_sweep(req, 100)
    assert len(runs) == 12
    combos = {(r.overrides["orbit.inc_deg"], r.overrides["orbit.ecc"]) for r in runs}
    assert len(combos) == 12
    assert {r.scenario.orbit.inc_deg for r in runs} == {10, 20, 30}
    assert sorted({r.overrides["orbit.ecc"] for r in runs}) == pytest.approx([0, 0.01 / 3, 0.02 / 3, 0.01])
    assert [r.index for r in runs] == list(range(12))


def test_monte_carlo_is_reproducible():
    disp = [{"path": "spacecraft.mass_kg", "distribution": "normal", "std": 0.1, "relative": True}]
    a = expand_sweep(mc(50, disp, seed=7), 100)
    b = expand_sweep(mc(50, disp, seed=7), 100)
    c = expand_sweep(mc(50, disp, seed=8), 100)
    assert [r.overrides for r in a] == [r.overrides for r in b]
    assert [r.seed for r in a] == [r.seed for r in b]
    assert [r.overrides for r in a] != [r.overrides for r in c]
    masses = np.array([r.scenario.spacecraft.mass_kg for r in a])
    assert abs(masses.mean() - 4.0) < 0.2 and 0.2 < masses.std() < 0.6  # 10 % of 4 kg


def test_uniform_dispersion_bounds():
    runs = expand_sweep(mc(200, [{"path": "orbit.inc_deg", "distribution": "uniform", "low": 40, "high": 50}]), 500)
    incs = [r.scenario.orbit.inc_deg for r in runs]
    assert min(incs) >= 40 and max(incs) <= 50


def test_list_index_paths():
    base = {"template": "attitude_rw"}
    runs = expand_sweep(grid([{"path": "spacecraft.inertia_kgm2.0", "values": [950.0, 1000.0]}], base), 10)
    assert [r.scenario.spacecraft.inertia_kgm2[0] for r in runs] == [950.0, 1000.0]
    assert runs[0].scenario.spacecraft.inertia_kgm2[1] == 800.0


def test_run_seeds_are_distinct_and_stable():
    seeds = [run_seed(42, i) for i in range(1000)]
    assert len(set(seeds)) == 1000
    assert seeds == [run_seed(42, i) for i in range(1000)]
    assert all(0 <= s < 2**31 for s in seeds)


def test_cap_is_checked_before_expansion():
    req = mc(10**6, [{"path": "orbit.inc_deg", "distribution": "normal", "std": 1}])
    with pytest.raises(SweepExpansionError, match="limit is 1000"):
        expand_sweep(req, 1000)


def test_invalid_generated_runs_are_reported():
    # A wide sma dispersion produces orbits below 100 km perigee.
    req = mc(50, [{"path": "orbit.sma_km", "distribution": "normal", "std": 400}],
             base={**ORBIT, "orbit": {"sma_km": 6600.0, "ecc": 0.0}})
    with pytest.raises(SweepExpansionError) as exc:
        expand_sweep(req, 100)
    assert exc.value.errors and "perigee" in str(exc.value.errors[0])


def test_bad_paths_rejected():
    with pytest.raises(SweepExpansionError, match="does not exist"):
        expand_sweep(grid([{"path": "orbit.nope", "values": [1]}]), 10)
    with pytest.raises(ValueError, match="template cannot be swept"):
        grid([{"path": "template", "values": ["attitude_rw"]}])
    with pytest.raises(ValueError, match="only once"):
        grid([{"path": "orbit.ecc", "values": [0]}, {"path": "orbit.ecc", "values": [0.1]}])


def test_kind_specific_fields():
    with pytest.raises(ValueError, match="num_runs"):
        SweepRequest.model_validate({"kind": "monte_carlo", "base": ORBIT})
    with pytest.raises(ValueError, match="at least one"):
        SweepRequest.model_validate({"kind": "grid", "base": ORBIT})


def test_get_set_path():
    d = {"a": {"b": [1, 2, {"c": 3}]}}
    assert get_path(d, "a.b.2.c") == 3
    set_path(d, "a.b.0", 10)
    assert d["a"]["b"][0] == 10
    with pytest.raises(SweepExpansionError):
        set_path(d, "a.x.y", 1)
