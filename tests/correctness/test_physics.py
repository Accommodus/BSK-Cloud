"""Physics correctness of the Basilisk-backed templates.

* orbit: two-body propagation against an analytic Kepler solution; conservation
  of energy and angular momentum; J2 nodal regression and drag decay against
  first-order analytic rates.
* attitude_rw: trajectories against a standalone rebuild of Basilisk's
  scenarioAttitudeFeedbackRW example (tests/reference/).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from bskcloud.scenarios import parse_scenario
from bskcloud.scenarios.models import EARTH_RADIUS_KM
from bskcloud.sim.base import SimContext, get_template

pytestmark = pytest.mark.basilisk

MU_EARTH = 3.986004415e14  # Basilisk's Earth GM [m^3/s^2]
J2_EARTH = 1.0826e-3


def run(scenario: dict, tmp_path, name: str = "run"):
    sc = parse_scenario(scenario)
    out = tmp_path / name
    out.mkdir()
    res = get_template(sc.template).run(sc, SimContext(output_dir=out, seed=1, render_plots=False))
    return sc, res, pd.read_parquet(out / "telemetry.parquet")


def kepler_positions(t: np.ndarray, a: float, e: float, inc: float, raan: float, argp: float, f0: float):
    """Analytic two-body positions [m] at times t [s] (independent of Basilisk)."""
    n = math.sqrt(MU_EARTH / a**3)
    e0 = 2 * math.atan(math.sqrt((1 - e) / (1 + e)) * math.tan(f0 / 2))
    m = (e0 - e * math.sin(e0)) + n * t
    ea = m.copy()
    for _ in range(50):  # Newton iterations on Kepler's equation
        ea -= (ea - e * np.sin(ea) - m) / (1 - e * np.cos(ea))
    f = 2 * np.arctan2(math.sqrt(1 + e) * np.sin(ea / 2), math.sqrt(1 - e) * np.cos(ea / 2))
    r = a * (1 - e * np.cos(ea))
    pq = np.stack([r * np.cos(f), r * np.sin(f), np.zeros_like(r)], axis=1)
    co, so, ci, si, cw, sw = (math.cos(raan), math.sin(raan), math.cos(inc), math.sin(inc), math.cos(argp),
                              math.sin(argp))
    rot = np.array([
        [co * cw - so * sw * ci, -co * sw - so * cw * ci, so * si],
        [so * cw + co * sw * ci, -so * sw + co * cw * ci, -co * si],
        [sw * si, cw * si, ci],
    ])
    return pq @ rot.T


# --------------------------------------------------------------------------- orbit


def test_two_body_matches_kepler(tmp_path):
    orbit = {"sma_km": 8000.0, "ecc": 0.1, "inc_deg": 40.0, "raan_deg": 30.0, "argp_deg": 60.0,
             "true_anomaly_deg": 20.0}
    period = 2 * math.pi * math.sqrt((8000e3) ** 3 / MU_EARTH)
    sc, res, df = run({"template": "orbit", "orbit": orbit,
                       "simulation": {"duration_s": round(2 * period), "step_s": 5.0, "log_interval_s": 20.0,
                                      "vizard": False}}, tmp_path)
    t = df["t_s"].to_numpy()
    r_sim = df[["r_N_x_km", "r_N_y_km", "r_N_z_km"]].to_numpy() * 1e3
    r_ref = kepler_positions(t, 8000e3, 0.1, *(math.radians(orbit[k]) for k in
                                                ("inc_deg", "raan_deg", "argp_deg", "true_anomaly_deg")))
    err = np.linalg.norm(r_sim - r_ref, axis=1)
    assert err.max() < 5.0, f"max position error {err.max():.3f} m over two orbits"
    assert res.metrics["reentered"] is False


def test_two_body_conserves_energy_and_elements(tmp_path):
    _, res, df = run({"template": "orbit", "orbit": {"sma_km": 7000.0, "ecc": 0.01, "inc_deg": 51.6},
                      "simulation": {"duration_s": 6000, "step_s": 10, "log_interval_s": 10, "vizard": False}},
                     tmp_path)
    energy = df["specific_energy_km2_s2"].to_numpy()
    assert np.ptp(energy) / abs(energy.mean()) < 1e-8
    assert np.ptp(df["sma_km"]) < 1e-3  # km
    assert np.ptp(df["inc_deg"]) < 1e-8
    assert np.ptp(np.unwrap(np.radians(df["raan_deg"].to_numpy()))) < 1e-9  # RAAN 0 may print as 360


def test_j2_nodal_regression_matches_secular_rate(tmp_path):
    a_km, e, inc = 7078.0, 0.001, 51.6
    duration = 86400.0
    _, res, df = run({"template": "orbit", "orbit": {"sma_km": a_km, "ecc": e, "inc_deg": inc},
                      "environment": {"j2": True},
                      "simulation": {"duration_s": duration, "step_s": 10, "log_interval_s": 30, "vizard": False}},
                     tmp_path)
    a, p = a_km * 1e3, a_km * 1e3 * (1 - e**2)
    n = math.sqrt(MU_EARTH / a**3)
    rate = -1.5 * n * J2_EARTH * (EARTH_RADIUS_KM * 1e3 / p) ** 2 * math.cos(math.radians(inc))  # rad/s
    period = 2 * math.pi / n
    t = df["t_s"].to_numpy()
    raan = np.unwrap(np.radians(df["raan_deg"].to_numpy()))
    # Average over the first and last orbit to remove short-period J2 terms.
    first, last = t < period, t > t[-1] - period
    measured = (raan[last].mean() - raan[first].mean()) / (t[last].mean() - t[first].mean())
    assert measured == pytest.approx(rate, rel=0.02)
    assert measured < 0  # prograde orbit regresses westward


def test_drag_decay_matches_analytic_rate(tmp_path):
    a_km = EARTH_RADIUS_KM + 400.0
    sc_spec = {"mass_kg": 4.0, "drag_area_m2": 0.03, "drag_coeff": 2.2}
    _, res, df = run({"template": "orbit", "orbit": {"sma_km": a_km, "ecc": 0.0, "inc_deg": 0.0},
                      "spacecraft": sc_spec, "environment": {"drag": True},
                      "simulation": {"duration_s": 5 * 5550, "step_s": 5, "log_interval_s": 30, "vizard": False}},
                     tmp_path)
    t, sma = df["t_s"].to_numpy(), df["sma_km"].to_numpy() * 1e3
    assert np.all(np.diff(sma[::20]) < 0)  # monotonic decay
    # First-order rate for a circular orbit: da/dt = -rho * sqrt(mu * a) * Cd A / m
    # (density of the 400 km band; inertial velocity, i.e. a non-rotating atmosphere).
    rho = 3.725e-12
    bc = sc_spec["drag_coeff"] * sc_spec["drag_area_m2"] / sc_spec["mass_kg"]
    expected = -rho * math.sqrt(MU_EARTH * a_km * 1e3) * bc
    measured = np.polyfit(t, sma, 1)[0]
    assert measured == pytest.approx(expected, rel=0.15)


def test_reentry_stops_the_run_early(tmp_path):
    _, res, df = run({"template": "orbit", "orbit": {"sma_km": EARTH_RADIUS_KM + 130.0, "ecc": 0.0},
                      "spacecraft": {"mass_kg": 1.0, "drag_area_m2": 1.0},
                      "environment": {"drag": True},
                      "simulation": {"duration_s": 20000, "step_s": 1, "log_interval_s": 10, "vizard": False}},
                     tmp_path)
    assert res.metrics["reentered"] is True
    assert df["t_s"].iloc[-1] < 20000


# --------------------------------------------------------------------------- attitude


def test_attitude_matches_basilisk_example(tmp_path):
    from tests.reference.attitude_feedback_rw_reference import (
        INERTIA, OMEGA_BN0_RAD_S, ORBIT, SIGMA_BN0, WHEEL_SPEEDS_RPM, run_reference,
    )

    ref = run_reference(duration_s=600.0, dt_s=0.1, log_dt_s=1.0)
    scenario = {
        "template": "attitude_rw",
        "orbit": {"sma_km": ORBIT["a_km"], "ecc": ORBIT["e"], "inc_deg": ORBIT["i_deg"],
                  "raan_deg": ORBIT["Omega_deg"], "argp_deg": ORBIT["omega_deg"], "true_anomaly_deg": ORBIT["f_deg"]},
        "spacecraft": {"mass_kg": 750.0, "inertia_kgm2": [INERTIA[0], INERTIA[4], INERTIA[8]]},
        "initial_attitude": {"sigma_BN": SIGMA_BN0, "omega_BN_B_deg_s": [math.degrees(w) for w in OMEGA_BN0_RAD_S]},
        "reaction_wheels": {"model": "Honeywell_HR16", "configuration": "orthogonal3", "max_momentum_Nms": 50.0,
                            "initial_speeds_rpm": WHEEL_SPEEDS_RPM},
        "control": {"pointing_mode": "inertial", "K": 3.5, "P": 30.0, "Ki": None, "fsw_period_s": 0.1},
        "simulation": {"duration_s": 600.0, "step_s": 0.1, "log_interval_s": 1.0, "vizard": False},
    }
    _, res, df = run(scenario, tmp_path)
    assert len(df) == len(ref["t_s"])
    np.testing.assert_allclose(df["t_s"], ref["t_s"])
    sigma = df[["sigma_BR_1", "sigma_BR_2", "sigma_BR_3"]].to_numpy()
    speeds = df[["rw1_speed_rpm", "rw2_speed_rpm", "rw3_speed_rpm"]].to_numpy()
    np.testing.assert_allclose(sigma, ref["sigma_BR"], atol=1e-8)
    np.testing.assert_allclose(speeds, ref["wheel_speeds_rpm"], atol=1e-4)
    # And the metrics are consistent with the trajectory.
    final_err_deg = math.degrees(4 * math.atan(np.linalg.norm(ref["sigma_BR"][-1])))
    assert res.metrics["final_pointing_error_deg"] == pytest.approx(final_err_deg, rel=1e-6)


@pytest.mark.parametrize("mode", ["inertial", "nadir", "velocity"])
def test_closed_loop_converges_in_every_mode(tmp_path, mode):
    _, res, df = run({"template": "attitude_rw", "control": {"pointing_mode": mode},
                      "simulation": {"duration_s": 900, "step_s": 0.1, "log_interval_s": 1, "vizard": False}},
                     tmp_path, mode)
    assert res.metrics["final_pointing_error_deg"] < 0.1
    assert res.metrics["settling_time_s"] is not None
    assert res.metrics["wheel_saturated"] is False


def test_constant_disturbance_loads_the_wheels(tmp_path):
    base = {"template": "attitude_rw", "simulation": {"duration_s": 1200, "step_s": 0.1, "log_interval_s": 2,
                                                       "vizard": False}}
    _, quiet, _ = run(base, tmp_path, "quiet")
    _, loaded, _ = run({**base, "disturbances": {"torque_Nm": [0.01, 0.0, 0.0]}}, tmp_path, "loaded")
    # Momentum accumulates in the wheels: 0.01 Nm for 1200 s = 12 Nms more on axis 1.
    assert loaded.metrics["max_wheel_momentum_Nms"] > quiet.metrics["max_wheel_momentum_Nms"]
