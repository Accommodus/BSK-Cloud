"""Scenario schemas.

These Pydantic models are the public contract of the service: the API validates
every request against them before anything is queued, and workers re-validate
the parameters they receive before building a Basilisk simulation.

This module must not import Basilisk: the API container does not install it.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, Optional, Union

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Physical constants. These match the values Basilisk uses for Earth
# (simIncludeGravBody / astroFunctions) so validation agrees with the physics.
EARTH_RADIUS_KM = 6378.1366
EARTH_MU_M3_S2 = 3.986004415e14
EARTH_ROTATION_RAD_S = 7.2921159e-5
MIN_PERIGEE_ALTITUDE_KM = 100.0

# Hard safety limits that apply regardless of deployment configuration.
# Deployments can set tighter limits (see bskcloud.config.Settings).
ABSOLUTE_MAX_DURATION_S = 7 * 86400.0
ABSOLUTE_MAX_INTEGRATION_STEPS = 20_000_000
ABSOLUTE_MAX_LOG_SAMPLES = 500_000

# Reaction wheel catalogue: Basilisk's rwFactory accepts only these momentum
# capacities for the Honeywell wheels (any other value calls exit()), and the
# small wheels have a fixed capacity.
RW_MOMENTUM_OPTIONS: dict[str, Optional[tuple[float, ...]]] = {
    "Honeywell_HR16": (50.0, 75.0, 100.0),
    "Honeywell_HR14": (25.0, 50.0, 75.0),
    "Honeywell_HR12": (12.0, 25.0, 50.0),
    "BCT_RWP015": None,  # fixed 0.015 Nms (CubeSat class)
    "NanoAvionics_RW0": None,  # fixed 0.020 Nms (CubeSat class)
}
RW_FIXED_MOMENTUM = {"BCT_RWP015": 0.015, "NanoAvionics_RW0": 0.020}
RW_MAX_SPEED_RPM = {
    "Honeywell_HR16": 6000.0,
    "Honeywell_HR14": 6000.0,
    "Honeywell_HR12": 6000.0,
    "BCT_RWP015": 6000.0,
    "NanoAvionics_RW0": 6500.0,
}

Vec3 = Annotated[list[float], Field(min_length=3, max_length=3)]


class StrictModel(BaseModel):
    """Base model: unknown fields are errors, so typos never pass silently."""

    model_config = ConfigDict(extra="forbid", validate_assignment=False)


# --------------------------------------------------------------------------
# Building blocks
# --------------------------------------------------------------------------


class OrbitSpec(StrictModel):
    """Initial orbit as classical orbital elements about Earth."""

    sma_km: float = Field(7000.0, gt=0, le=1_000_000, description="Semi-major axis [km]")
    ecc: float = Field(0.001, ge=0, lt=0.95, description="Eccentricity [-]")
    inc_deg: float = Field(45.0, ge=0, le=180, description="Inclination [deg]")
    raan_deg: float = Field(0.0, ge=0, le=360, description="Right ascension of ascending node [deg]")
    argp_deg: float = Field(0.0, ge=0, le=360, description="Argument of periapsis [deg]")
    true_anomaly_deg: float = Field(0.0, ge=-360, le=360, description="True anomaly [deg]")

    @model_validator(mode="after")
    def _perigee_above_surface(self) -> "OrbitSpec":
        perigee_alt = self.perigee_altitude_km
        if perigee_alt < MIN_PERIGEE_ALTITUDE_KM:
            where = "below the Earth's surface" if perigee_alt < 0 else "inside the dense atmosphere"
            raise ValueError(
                f"orbit perigee altitude is {perigee_alt:.1f} km ({where}); "
                f"it must be at least {MIN_PERIGEE_ALTITUDE_KM:.0f} km"
            )
        return self

    @property
    def perigee_altitude_km(self) -> float:
        return self.sma_km * (1.0 - self.ecc) - EARTH_RADIUS_KM

    @property
    def apogee_altitude_km(self) -> float:
        return self.sma_km * (1.0 + self.ecc) - EARTH_RADIUS_KM

    @property
    def period_s(self) -> float:
        a_m = self.sma_km * 1e3
        return 2.0 * math.pi * math.sqrt(a_m**3 / EARTH_MU_M3_S2)


class SpacecraftSpec(StrictModel):
    """Rigid hub mass properties and drag properties."""

    mass_kg: float = Field(750.0, gt=0, le=100_000, description="Hub mass [kg]")
    inertia_kgm2: list[float] = Field(
        default_factory=lambda: [900.0, 800.0, 600.0],
        description="Hub inertia about its center of mass in body axes [kg m^2]: either "
        "3 principal values [Ixx, Iyy, Izz] or a full row-major 3x3 matrix (9 values).",
    )
    drag_area_m2: float = Field(1.0, gt=0, le=1000, description="Projected drag area [m^2]")
    drag_coeff: float = Field(2.2, gt=0, le=10, description="Drag coefficient [-]")

    @field_validator("inertia_kgm2")
    @classmethod
    def _valid_inertia(cls, v: list[float]) -> list[float]:
        if len(v) not in (3, 9):
            raise ValueError("inertia_kgm2 must have 3 (diagonal) or 9 (full matrix) values")
        m = np.diag(v) if len(v) == 3 else np.array(v, dtype=float).reshape(3, 3)
        if not np.allclose(m, m.T, rtol=1e-9, atol=1e-9):
            raise ValueError("inertia matrix must be symmetric")
        eig = np.linalg.eigvalsh(m)
        if np.any(eig <= 0):
            raise ValueError("inertia matrix must be positive definite")
        # Triangle inequality on principal moments: a physical rigid body has
        # I1 + I2 >= I3 for every permutation.
        tol = 1e-9 * float(np.max(eig))
        for k in range(3):
            i, j = [n for n in range(3) if n != k]
            if eig[i] + eig[j] < eig[k] - tol:
                raise ValueError("principal moments of inertia violate the triangle inequality")
        return [float(x) for x in v]

    def inertia_matrix(self) -> list[float]:
        """Row-major 3x3 inertia matrix."""
        v = self.inertia_kgm2
        if len(v) == 3:
            return [v[0], 0.0, 0.0, 0.0, v[1], 0.0, 0.0, 0.0, v[2]]
        return list(v)


class SimulationSpec(StrictModel):
    """Integration and logging settings."""

    duration_s: float = Field(600.0, gt=0, le=ABSOLUTE_MAX_DURATION_S, description="Simulated time [s]")
    step_s: float = Field(0.1, ge=0.001, le=600, description="Dynamics integration step [s]")
    log_interval_s: float = Field(1.0, gt=0, le=3600, description="Telemetry sampling interval [s]")
    vizard: bool = Field(True, description="Write a Vizard .bin playback file")

    @model_validator(mode="after")
    def _bounded_work(self) -> "SimulationSpec":
        if self.log_interval_s < self.step_s:
            raise ValueError("log_interval_s must be >= step_s")
        if self.duration_s < self.step_s:
            raise ValueError("duration_s must be >= step_s")
        steps = self.duration_s / self.step_s
        if steps > ABSOLUTE_MAX_INTEGRATION_STEPS:
            raise ValueError(
                f"duration_s / step_s = {steps:.0f} integration steps exceeds the limit of "
                f"{ABSOLUTE_MAX_INTEGRATION_STEPS}"
            )
        samples = self.duration_s / self.log_interval_s
        if samples > ABSOLUTE_MAX_LOG_SAMPLES:
            raise ValueError(
                f"duration_s / log_interval_s = {samples:.0f} samples exceeds the limit of "
                f"{ABSOLUTE_MAX_LOG_SAMPLES}"
            )
        return self

    @property
    def integration_steps(self) -> int:
        return int(math.ceil(self.duration_s / self.step_s))


class EnvironmentSpec(StrictModel):
    """Orbital perturbations for the orbit propagation template."""

    j2: bool = Field(False, description="Include Earth oblateness (J2) via spherical harmonics")
    drag: bool = Field(False, description="Include atmospheric drag (exponential atmosphere)")
    atmosphere_ref_altitude_km: Optional[float] = Field(
        None,
        ge=0,
        le=1000,
        description="Reference altitude for the exponential atmosphere. Defaults to the "
        "table band containing the initial perigee altitude.",
    )
    atmosphere_ref_density_kg_m3: Optional[float] = Field(None, gt=0, le=2.0)
    atmosphere_scale_height_km: Optional[float] = Field(None, gt=0, le=1000)


class InitialAttitudeSpec(StrictModel):
    sigma_BN: Vec3 = Field(
        default_factory=lambda: [0.1, 0.2, -0.3],
        description="Initial attitude as Modified Rodrigues Parameters, body relative to inertial",
    )
    omega_BN_B_deg_s: Vec3 = Field(
        default_factory=lambda: [0.06, -0.57, 1.72],
        description="Initial body angular velocity in body axes [deg/s]",
    )

    @field_validator("omega_BN_B_deg_s")
    @classmethod
    def _rate_bound(cls, v: list[float]) -> list[float]:
        if any(abs(x) > 60.0 for x in v):
            raise ValueError("initial body rates must be within +/-60 deg/s per axis")
        return v

    @field_validator("sigma_BN")
    @classmethod
    def _mrp_bound(cls, v: list[float]) -> list[float]:
        if any(not math.isfinite(x) for x in v) or math.sqrt(sum(x * x for x in v)) > 1e3:
            raise ValueError("sigma_BN must be finite (|sigma| <= 1000)")
        return v


class ReactionWheelSpec(StrictModel):
    model: Literal["Honeywell_HR16", "Honeywell_HR14", "Honeywell_HR12", "BCT_RWP015", "NanoAvionics_RW0"] = (
        "Honeywell_HR16"
    )
    configuration: Literal["orthogonal3", "pyramid4"] = Field(
        "orthogonal3", description="Three wheels on the body axes, or four in a pyramid"
    )
    pyramid_angle_deg: float = Field(
        54.7356, gt=5, lt=85, description="Pyramid wheel elevation from the body x-y plane [deg]"
    )
    max_momentum_Nms: Optional[float] = Field(
        50.0, description="Wheel momentum capacity [Nms]; must be a catalogue option for Honeywell wheels"
    )
    initial_speeds_rpm: Optional[list[float]] = Field(
        default_factory=lambda: [100.0, 200.0, 300.0],
        description="Initial wheel speeds [rpm], one per wheel",
    )

    @property
    def num_wheels(self) -> int:
        return 3 if self.configuration == "orthogonal3" else 4

    @property
    def max_speed_rpm(self) -> float:
        return RW_MAX_SPEED_RPM[self.model]

    @property
    def effective_max_momentum_Nms(self) -> float:
        if self.model in RW_FIXED_MOMENTUM:
            return RW_FIXED_MOMENTUM[self.model]
        assert self.max_momentum_Nms is not None
        return float(self.max_momentum_Nms)

    @model_validator(mode="after")
    def _check(self) -> "ReactionWheelSpec":
        options = RW_MOMENTUM_OPTIONS[self.model]
        if options is not None:
            if self.max_momentum_Nms is None or float(self.max_momentum_Nms) not in options:
                raise ValueError(
                    f"{self.model} supports max_momentum_Nms in {list(options)}; got {self.max_momentum_Nms}"
                )
        if self.initial_speeds_rpm is not None:
            if len(self.initial_speeds_rpm) != self.num_wheels:
                raise ValueError(
                    f"initial_speeds_rpm must have {self.num_wheels} entries for the {self.configuration} configuration"
                )
            limit = self.max_speed_rpm
            if any(abs(s) > limit for s in self.initial_speeds_rpm):
                raise ValueError(f"initial wheel speeds must be within +/-{limit:.0f} rpm for {self.model}")
        return self

    def spin_axes(self) -> list[list[float]]:
        if self.configuration == "orthogonal3":
            return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        el = math.radians(self.pyramid_angle_deg)
        axes = []
        for k in range(4):
            az = math.radians(45.0 + 90.0 * k)
            axes.append([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])
        return axes


class ControlSpec(StrictModel):
    pointing_mode: Literal["inertial", "nadir", "velocity"] = Field(
        "inertial",
        description="inertial: hold target_sigma_RN; nadir: Hill-frame pointing (hillPoint); "
        "velocity: velocity-direction pointing (velocityPoint)",
    )
    target_sigma_RN: Vec3 = Field(
        default_factory=lambda: [0.0, 0.0, 0.0], description="Inertial target attitude (MRP), inertial mode only"
    )
    K: float = Field(3.5, gt=0, le=1e4, description="MRP feedback proportional gain [Nm]")
    P: float = Field(30.0, gt=0, le=1e5, description="Rate feedback gain [Nms]")
    Ki: Optional[float] = Field(
        None, gt=0, le=10, description="Integral gain [1/s]; omit to disable integral feedback"
    )
    integral_limit: float = Field(0.1, gt=0, le=100)
    fsw_period_s: float = Field(0.5, ge=0.001, le=60, description="Flight software update period [s]")
    settle_threshold_deg: float = Field(1.0, gt=0, le=90, description="Pointing error threshold for settling time")


class NavigationSpec(StrictModel):
    """simpleNav sensor errors (1-sigma, Gauss-Markov bounded by 3x sigma)."""

    att_noise_deg: float = Field(0.0, ge=0, le=10)
    rate_noise_deg_s: float = Field(0.0, ge=0, le=5)
    pos_noise_m: float = Field(0.0, ge=0, le=1e5)
    vel_noise_m_s: float = Field(0.0, ge=0, le=1e3)


class DisturbanceSpec(StrictModel):
    torque_Nm: Vec3 = Field(
        default_factory=lambda: [0.0, 0.0, 0.0], description="Constant external torque in body axes [Nm]"
    )
    gravity_gradient: bool = Field(False, description="Include gravity-gradient torque")

    @field_validator("torque_Nm")
    @classmethod
    def _torque_bound(cls, v: list[float]) -> list[float]:
        if any(abs(x) > 10.0 for x in v):
            raise ValueError("disturbance torque components must be within +/-10 Nm")
        return v


# --------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------


def _orbit_sim_defaults() -> SimulationSpec:
    return SimulationSpec(duration_s=5800.0, step_s=10.0, log_interval_s=10.0, vizard=True)


def _attitude_sim_defaults() -> SimulationSpec:
    return SimulationSpec(duration_s=600.0, step_s=0.1, log_interval_s=1.0, vizard=True)


class OrbitScenario(StrictModel):
    """Template 1: orbit propagation (two-body, optional J2 and drag)."""

    template: Literal["orbit"] = "orbit"
    name: str = Field("orbit propagation", max_length=200)
    orbit: OrbitSpec = Field(default_factory=lambda: OrbitSpec(sma_km=6778.0, ecc=0.0005, inc_deg=51.6))
    spacecraft: SpacecraftSpec = Field(
        default_factory=lambda: SpacecraftSpec(mass_kg=4.0, inertia_kgm2=[0.02, 0.03, 0.04], drag_area_m2=0.03)
    )
    environment: EnvironmentSpec = Field(default_factory=EnvironmentSpec)
    simulation: SimulationSpec = Field(default_factory=_orbit_sim_defaults)


class AttitudeScenario(StrictModel):
    """Template 2: reaction-wheel attitude control.

    Adapted from Basilisk's scenarioAttitudeFeedbackRW example.
    """

    template: Literal["attitude_rw"] = "attitude_rw"
    name: str = Field("reaction wheel attitude control", max_length=200)
    orbit: OrbitSpec = Field(
        default_factory=lambda: OrbitSpec(
            sma_km=10000.0, ecc=0.01, inc_deg=33.3, raan_deg=48.2, argp_deg=347.8, true_anomaly_deg=85.3
        )
    )
    spacecraft: SpacecraftSpec = Field(default_factory=SpacecraftSpec)
    initial_attitude: InitialAttitudeSpec = Field(default_factory=InitialAttitudeSpec)
    reaction_wheels: ReactionWheelSpec = Field(default_factory=ReactionWheelSpec)
    control: ControlSpec = Field(default_factory=ControlSpec)
    navigation: NavigationSpec = Field(default_factory=NavigationSpec)
    disturbances: DisturbanceSpec = Field(default_factory=DisturbanceSpec)
    simulation: SimulationSpec = Field(default_factory=_attitude_sim_defaults)

    @model_validator(mode="after")
    def _fsw_vs_dynamics(self) -> "AttitudeScenario":
        if self.control.fsw_period_s < self.simulation.step_s:
            raise ValueError("control.fsw_period_s must be >= simulation.step_s")
        return self


class DiagnosticScenario(StrictModel):
    """Diagnostic template used to test the distributed system itself.

    It burns CPU for a fixed wall-clock time and can inject failures
    (Python exceptions or hard process crashes). It does not use Basilisk.
    Deployments can disable it (BSK_ALLOW_DIAGNOSTIC_TEMPLATE=false).
    """

    template: Literal["diagnostic"] = "diagnostic"
    name: str = Field("diagnostic", max_length=200)
    work_s: float = Field(1.0, ge=0, le=600, description="CPU time to burn [s]")
    fail_probability: float = Field(0.0, ge=0, le=1, description="Chance of raising an exception")
    crash_probability: float = Field(0.0, ge=0, le=1, description="Chance of a hard process crash")
    output_kb: int = Field(16, ge=0, le=10_240, description="Size of the dummy output file [KiB]")


Scenario = Annotated[Union[OrbitScenario, AttitudeScenario, DiagnosticScenario], Field(discriminator="template")]

TEMPLATE_MODELS: dict[str, type[StrictModel]] = {
    "orbit": OrbitScenario,
    "attitude_rw": AttitudeScenario,
    "diagnostic": DiagnosticScenario,
}

TEMPLATE_DESCRIPTIONS = {
    "orbit": "Orbit propagation about Earth: two-body gravity with optional J2 and atmospheric drag. "
    "Outputs position, altitude, orbital elements and ground track.",
    "attitude_rw": "Reaction-wheel attitude control (MRP feedback) with inertial, nadir or velocity "
    "pointing, sensor noise and disturbance torques. Outputs pointing error, rates, wheel speeds and torques.",
    "diagnostic": "System test template: burns CPU for a fixed time and can inject failures. No physics.",
}


def parse_scenario(data: dict) -> StrictModel:
    """Validate a raw dict into the matching scenario model."""
    template = data.get("template")
    model = TEMPLATE_MODELS.get(template)  # type: ignore[arg-type]
    if model is None:
        raise ValueError(f"unknown template {template!r}; expected one of {sorted(TEMPLATE_MODELS)}")
    return model.model_validate(data)


def estimated_cost(scenario: StrictModel) -> float:
    """Rough relative cost of a scenario (integration steps), used for quotas."""
    if isinstance(scenario, DiagnosticScenario):
        return scenario.work_s * 1e4
    sim: SimulationSpec = scenario.simulation  # type: ignore[attr-defined]
    return float(sim.integration_steps)
