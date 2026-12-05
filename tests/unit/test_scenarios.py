"""Scenario validation: bad inputs are rejected at the API, before reaching a worker."""

import pytest
from pydantic import ValidationError

from bskcloud.scenarios import parse_scenario
from bskcloud.scenarios.models import TEMPLATE_MODELS, estimated_cost


@pytest.mark.parametrize("name", sorted(TEMPLATE_MODELS))
def test_defaults_are_valid(name):
    sc = parse_scenario({"template": name})
    assert sc.template == name
    # Defaults round-trip through JSON (what goes into the SimJob message).
    assert parse_scenario(sc.model_dump(mode="json")) == sc


def test_unknown_template_rejected():
    with pytest.raises(ValueError, match="unknown template"):
        parse_scenario({"template": "warp_drive"})


def test_unknown_fields_rejected():
    with pytest.raises(ValidationError, match="extra"):
        parse_scenario({"template": "orbit", "orbit": {"sma_km": 7000, "bogus": 1}})


def test_perigee_below_100km_rejected():
    with pytest.raises(ValidationError, match="perigee"):
        parse_scenario({"template": "orbit", "orbit": {"sma_km": 6450.0, "ecc": 0.0}})


@pytest.mark.parametrize("inertia, msg", [
    ([1.0, 2.0], "3 \\(diagonal\\) or 9"),
    ([1, 0.5, 0, 0, 1, 0, 0, 0, 1], "symmetric"),
    ([1.0, -2.0, 3.0], "positive definite"),
    ([1.0, 1.0, 5.0], "triangle inequality"),
])
def test_bad_inertia_rejected(inertia, msg):
    with pytest.raises(ValidationError, match=msg):
        parse_scenario({"template": "attitude_rw", "spacecraft": {"inertia_kgm2": inertia}})


def test_full_inertia_matrix_accepted():
    sc = parse_scenario({"template": "attitude_rw",
                         "spacecraft": {"inertia_kgm2": [900, 10, 0, 10, 800, 0, 0, 0, 600]}})
    assert len(sc.spacecraft.inertia_kgm2) == 9


def test_reaction_wheel_catalogue_momentum_enforced():
    # Basilisk exits the whole process for an HR16 momentum outside its catalogue.
    with pytest.raises(ValidationError, match="max_momentum"):
        parse_scenario({"template": "attitude_rw", "reaction_wheels": {"model": "Honeywell_HR16",
                                                                       "max_momentum_Nms": 42.0}})


def test_pyramid_needs_four_wheel_speeds():
    with pytest.raises(ValidationError, match="4 entries"):
        parse_scenario({"template": "attitude_rw", "reaction_wheels": {"configuration": "pyramid4"}})
    sc = parse_scenario({"template": "attitude_rw", "reaction_wheels": {
        "configuration": "pyramid4", "initial_speeds_rpm": [0, 0, 0, 0]}})
    assert sc.reaction_wheels.configuration == "pyramid4"


@pytest.mark.parametrize("sim, msg", [
    ({"duration_s": 10, "step_s": 1, "log_interval_s": 0.5}, "log_interval_s"),
    ({"duration_s": 0.5, "step_s": 1, "log_interval_s": 1}, "duration_s"),
])
def test_simulation_spec_consistency(sim, msg):
    with pytest.raises(ValidationError, match=msg):
        parse_scenario({"template": "orbit", "simulation": sim})


def test_fsw_period_must_not_be_shorter_than_step():
    with pytest.raises(ValidationError, match="fsw_period_s"):
        parse_scenario({"template": "attitude_rw", "control": {"fsw_period_s": 0.05},
                        "simulation": {"step_s": 0.1}})


def test_rate_limits_on_initial_attitude():
    with pytest.raises(ValidationError, match="60 deg/s"):
        parse_scenario({"template": "attitude_rw", "initial_attitude": {"omega_BN_B_deg_s": [0, 0, 90]}})


def test_estimated_cost_counts_integration_steps():
    sc = parse_scenario({"template": "orbit", "simulation": {"duration_s": 1000, "step_s": 10,
                                                             "log_interval_s": 10}})
    assert estimated_cost(sc) == pytest.approx(100, abs=1)


def test_orbit_period():
    sc = parse_scenario({"template": "orbit", "orbit": {"sma_km": 6778.0, "ecc": 0.0}})
    assert sc.orbit.period_s == pytest.approx(5553.6, rel=1e-3)
