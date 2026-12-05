"""Shared Basilisk building blocks for the templates."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from Basilisk.simulation import spacecraft
from Basilisk.utilities import macros, orbitalMotion, simHelpers, simIncludeGravBody

from ..scenarios.models import EARTH_RADIUS_KM, OrbitSpec, SpacecraftSpec

# Normalized C20 of the EGM96/GGM03 Earth models (J2 = -C20 * sqrt(5) ~ 1.0826e-3).
EARTH_C20_NORMALIZED = -4.841653717360e-04

# Piecewise exponential atmosphere (Vallado, "Fundamentals of Astrodynamics and
# Applications", Table 8-4): (base altitude km, density kg/m^3, scale height km).
ATMOSPHERE_TABLE = [
    (0, 1.225, 7.249), (25, 3.899e-2, 6.349), (30, 1.774e-2, 6.682), (40, 3.972e-3, 7.554),
    (50, 1.057e-3, 8.382), (60, 3.206e-4, 7.714), (70, 8.770e-5, 6.549), (80, 1.905e-5, 5.799),
    (90, 3.396e-6, 5.382), (100, 5.297e-7, 5.877), (110, 9.661e-8, 7.263), (120, 2.438e-8, 9.473),
    (130, 8.484e-9, 12.636), (140, 3.845e-9, 16.149), (150, 2.070e-9, 22.523), (180, 5.464e-10, 29.740),
    (200, 2.789e-10, 37.105), (250, 7.248e-11, 45.546), (300, 2.418e-11, 53.628), (350, 9.518e-12, 53.298),
    (400, 3.725e-12, 58.515), (450, 1.585e-12, 60.828), (500, 6.967e-13, 63.822), (600, 1.454e-13, 71.835),
    (700, 3.614e-14, 88.667), (800, 1.170e-14, 124.64), (900, 5.245e-15, 181.05), (1000, 3.019e-15, 268.00),
]


def atmosphere_band(alt_km: float) -> tuple[float, float, float]:
    """Return (reference altitude km, reference density, scale height km) for an altitude."""
    band = ATMOSPHERE_TABLE[0]
    for row in ATMOSPHERE_TABLE:
        if alt_km >= row[0]:
            band = row
    return band


def write_j2_gravity_file(workdir: Path) -> Path:
    """Write a degree-2 spherical harmonics file (JPL CSV format) containing only J2.

    Basilisk's spherical-harmonics model reads coefficients from a file; generating
    the tiny J2-only file locally avoids downloading the full GGM03S support data.
    """
    path = workdir / "earth_J2_only.csv"
    req_m = EARTH_RADIUS_KM * 1e3
    mu = simIncludeGravBody.gravBodyFactory().createEarth().mu
    rows = [
        f"{req_m:.10e},{mu:.10e},0.0,2,2,1,0.0,0.0",
        "0,0,1.0,0.0",
        "1,0,0.0,0.0",
        "1,1,0.0,0.0",
        f"2,0,{EARTH_C20_NORMALIZED:.12e},0.0",
        "2,1,0.0,0.0",
        "2,2,0.0,0.0",
    ]
    path.write_text("\n".join(rows) + "\n")
    return path


def make_spacecraft(spec: SpacecraftSpec, tag: str = "bskSat") -> spacecraft.Spacecraft:
    sc = spacecraft.Spacecraft()
    sc.ModelTag = tag
    sc.hub.mHub = float(spec.mass_kg)
    sc.hub.r_BcB_B = [[0.0], [0.0], [0.0]]
    sc.hub.IHubPntBc_B = simHelpers.np2EigenMatrix3d(spec.inertia_matrix())
    return sc


def make_earth(gravity_factory: simIncludeGravBody.gravBodyFactory, j2: bool, workdir: Path):
    earth = gravity_factory.createEarth()
    earth.isCentralBody = True
    if j2:
        earth.useSphericalHarmonicsGravityModel(str(write_j2_gravity_file(workdir)), 2)
    return earth


def initial_state(orbit: OrbitSpec, mu: float) -> tuple[np.ndarray, np.ndarray]:
    oe = orbitalMotion.ClassicElements()
    oe.a = orbit.sma_km * 1e3
    oe.e = orbit.ecc
    oe.i = orbit.inc_deg * macros.D2R
    oe.Omega = orbit.raan_deg * macros.D2R
    oe.omega = orbit.argp_deg * macros.D2R
    oe.f = orbit.true_anomaly_deg * macros.D2R
    r_n, v_n = orbitalMotion.elem2rv(mu, oe)
    return np.asarray(r_n, dtype=float), np.asarray(v_n, dtype=float)


def rv_to_elements(mu: float, r: np.ndarray, v: np.ndarray) -> dict[str, np.ndarray]:
    """Vectorized osculating elements for arrays of position/velocity [m, m/s]."""
    r = np.atleast_2d(r)
    v = np.atleast_2d(v)
    rmag = np.linalg.norm(r, axis=1)
    vmag = np.linalg.norm(v, axis=1)
    h = np.cross(r, v)
    hmag = np.linalg.norm(h, axis=1)
    energy = 0.5 * vmag**2 - mu / rmag
    with np.errstate(divide="ignore", invalid="ignore"):
        a = -mu / (2.0 * energy)
        e_vec = ((vmag**2 - mu / rmag)[:, None] * r - np.sum(r * v, axis=1)[:, None] * v) / mu
        ecc = np.linalg.norm(e_vec, axis=1)
        inc = np.arccos(np.clip(h[:, 2] / hmag, -1.0, 1.0))
        n_vec = np.stack([-h[:, 1], h[:, 0], np.zeros_like(hmag)], axis=1)
        raan = np.mod(np.arctan2(n_vec[:, 1], n_vec[:, 0]), 2 * math.pi)
    return {"sma": a, "ecc": ecc, "inc": inc, "raan": raan, "energy": energy, "h": hmag}


def geodetic_track(t_s: np.ndarray, r: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Spherical-Earth latitude/longitude [deg] assuming GMST = 0 at t = 0."""
    from ..scenarios.models import EARTH_ROTATION_RAD_S

    rmag = np.linalg.norm(r, axis=1)
    lat = np.degrees(np.arcsin(np.clip(r[:, 2] / rmag, -1, 1)))
    lon = np.degrees(np.arctan2(r[:, 1], r[:, 0]) - EARTH_ROTATION_RAD_S * t_s)
    lon = (lon + 180.0) % 360.0 - 180.0
    return lat, lon


def break_wraps(lon: np.ndarray) -> np.ndarray:
    """Insert NaNs where longitude wraps so ground-track lines don't streak across the map."""
    lon = lon.astype(float).copy()
    jumps = np.where(np.abs(np.diff(lon)) > 180.0)[0]
    lon[jumps + 1] = np.nan
    return lon
