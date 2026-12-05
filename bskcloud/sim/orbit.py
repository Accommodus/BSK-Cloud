"""Template 1: orbit propagation (adapted from Basilisk's scenarioBasicOrbit)."""

from __future__ import annotations

import time

import numpy as np
from Basilisk.simulation import dragDynamicEffector, exponentialAtmosphere
from Basilisk.utilities import SimulationBaseClass, macros, simIncludeGravBody, vizSupport

from ..scenarios.models import EARTH_RADIUS_KM, OrbitScenario
from .base import SimContext, SimResult, Template, run_chunked
from .bsk_common import (
    atmosphere_band,
    break_wraps,
    geodetic_track,
    initial_state,
    make_earth,
    make_spacecraft,
    rv_to_elements,
)
from .outputs import clean_metrics, write_parquet, write_preview, write_summary_plot

REENTRY_ALTITUDE_KM = 80.0


def build_orbit_sim(sc: OrbitScenario, ctx: SimContext):
    """Build the Basilisk simulation. Returns (sim, handles dict)."""
    sim_spec = sc.simulation
    sc_sim = SimulationBaseClass.SimBaseClass()
    sc_sim.SetProgressBar(False)
    proc = sc_sim.CreateNewProcess("dynProcess")
    proc.addTask(sc_sim.CreateNewTask("dynTask", macros.sec2nano(sim_spec.step_s)))

    sc_obj = make_spacecraft(sc.spacecraft)
    sc_sim.AddModelToTask("dynTask", sc_obj)

    grav = simIncludeGravBody.gravBodyFactory()
    earth = make_earth(grav, sc.environment.j2, ctx.output_dir)
    grav.addBodiesTo(sc_obj)
    mu = earth.mu

    atmo_info = None
    if sc.environment.drag:
        perigee_km = sc.orbit.perigee_altitude_km
        h0, rho0, scale_h = atmosphere_band(perigee_km)
        if sc.environment.atmosphere_ref_altitude_km is not None:
            h0 = sc.environment.atmosphere_ref_altitude_km
            rho0, scale_h = atmosphere_band(h0)[1:]
        if sc.environment.atmosphere_ref_density_kg_m3 is not None:
            rho0 = sc.environment.atmosphere_ref_density_kg_m3
        if sc.environment.atmosphere_scale_height_km is not None:
            scale_h = sc.environment.atmosphere_scale_height_km
        # Basilisk's exponentialAtmosphere computes rho = rho_base * exp(-alt / H) with
        # alt measured from planetRadius. Moving the reference surface to R + h0 gives
        # rho = rho(h0) * exp(-(h - h0) / H): one band of the piecewise model.
        atmo = exponentialAtmosphere.ExponentialAtmosphere()
        atmo.ModelTag = "expAtmosphere"
        atmo.planetRadius = (EARTH_RADIUS_KM + h0) * 1e3
        atmo.baseDensity = rho0
        atmo.scaleHeight = scale_h * 1e3
        atmo.envMinReach = -1e9
        atmo.envMaxReach = 1e12
        atmo.addSpacecraftToModel(sc_obj.scStateOutMsg)
        sc_sim.AddModelToTask("dynTask", atmo)

        drag = dragDynamicEffector.DragDynamicEffector()
        drag.ModelTag = "drag"
        drag.coreParams.projectedArea = sc.spacecraft.drag_area_m2
        drag.coreParams.dragCoeff = sc.spacecraft.drag_coeff
        drag.coreParams.comOffset = [0.0, 0.0, 0.0]
        drag.atmoDensInMsg.subscribeTo(atmo.envOutMsgs[0])
        sc_obj.addDynamicEffector(drag)
        sc_sim.AddModelToTask("dynTask", drag)
        atmo_info = {"ref_altitude_km": h0, "ref_density_kg_m3": rho0, "scale_height_km": scale_h}

    r0, v0 = initial_state(sc.orbit, mu)
    sc_obj.hub.r_CN_NInit = r0
    sc_obj.hub.v_CN_NInit = v0

    log_ns = macros.sec2nano(sim_spec.log_interval_s)
    state_log = sc_obj.scStateOutMsg.recorder(log_ns)
    sc_sim.AddModelToTask("dynTask", state_log)

    viz_path = None
    if sim_spec.vizard:
        viz_dt = max(sim_spec.log_interval_s, sim_spec.step_s)
        proc.addTask(sc_sim.CreateNewTask("vizTask", macros.sec2nano(viz_dt)))
        viz_path = ctx.output_dir / "vizard.bin"
        viz = vizSupport.enableUnityVisualization(sc_sim, "vizTask", sc_obj, saveFile=str(viz_path))
        viz.settings.orbitLinesOn = 1
        viz.settings.spacecraftCSon = 1

    handles = {
        "sc": sc_obj,
        "state_log": state_log,
        "mu": mu,
        "r0": r0,
        "v0": v0,
        "viz_path": viz_path,
        "atmosphere": atmo_info,
        "grav": grav,
    }
    return sc_sim, handles


class OrbitTemplate(Template):
    name = "orbit"

    def run(self, scenario: OrbitScenario, ctx: SimContext) -> SimResult:
        t_build = time.perf_counter()
        sc_sim, h = build_orbit_sim(scenario, ctx)
        sc_sim.InitializeSimulation()
        build_time = time.perf_counter() - t_build

        reentered = {"flag": False, "t": None}
        sc_obj = h["sc"]

        def check_altitude(t_ns: int) -> bool:
            r = np.asarray(sc_obj.scStateOutMsg.read().r_BN_N)
            if np.linalg.norm(r) / 1e3 - EARTH_RADIUS_KM < REENTRY_ALTITUDE_KM:
                reentered["flag"], reentered["t"] = True, t_ns * macros.NANO2SEC
                return False
            return True

        duration_ns = macros.sec2nano(scenario.simulation.duration_s)
        wall = run_chunked(sc_sim, duration_ns, ctx, chunks=50, on_chunk=check_altitude)

        t_out = time.perf_counter()
        log = h["state_log"]
        t = log.times() * macros.NANO2SEC
        r = np.asarray(log.r_BN_N)
        v = np.asarray(log.v_BN_N)
        mu = h["mu"]
        rmag_km = np.linalg.norm(r, axis=1) / 1e3
        alt = rmag_km - EARTH_RADIUS_KM
        el = rv_to_elements(mu, r, v)
        lat, lon = geodetic_track(t, r)

        columns = {
            "t_s": t,
            "r_N_x_km": r[:, 0] / 1e3, "r_N_y_km": r[:, 1] / 1e3, "r_N_z_km": r[:, 2] / 1e3,
            "v_N_x_km_s": v[:, 0] / 1e3, "v_N_y_km_s": v[:, 1] / 1e3, "v_N_z_km_s": v[:, 2] / 1e3,
            "altitude_km": alt,
            "sma_km": el["sma"] / 1e3,
            "ecc": el["ecc"],
            "inc_deg": np.degrees(el["inc"]),
            "raan_deg": np.degrees(el["raan"]),
            "specific_energy_km2_s2": el["energy"] / 1e6,
            "lat_deg": lat,
            "lon_deg": lon,
        }
        units = {
            "t_s": "s", "altitude_km": "km", "sma_km": "km", "ecc": "-", "inc_deg": "deg",
            "raan_deg": "deg", "specific_energy_km2_s2": "km^2/s^2", "lat_deg": "deg", "lon_deg": "deg",
            **{k: "km" for k in ("r_N_x_km", "r_N_y_km", "r_N_z_km")},
            **{k: "km/s" for k in ("v_N_x_km_s", "v_N_y_km_s", "v_N_z_km_s")},
        }
        files = [write_parquet(columns, ctx.output_dir / "telemetry.parquet",
                               metadata={"job_id": ctx.job_id, "template": self.name,
                                         "scenario": scenario.model_dump(mode="json")}, units=units)]

        series = {k: v for k, v in columns.items() if k != "t_s"}
        series["lon_deg"] = break_wraps(lon)
        groups = [
            {"title": "Orbit (inertial frame)", "type": "3d", "x": "r_N_x_km", "y": "r_N_y_km", "z": "r_N_z_km",
             "earth_radius_km": EARTH_RADIUS_KM},
            {"title": "Altitude", "type": "line", "y": ["altitude_km"], "ylabel": "km"},
            {"title": "Ground track", "type": "geo", "lat": "lat_deg", "lon": "lon_deg"},
            {"title": "Semi-major axis", "type": "line", "y": ["sma_km"], "ylabel": "km"},
            {"title": "Eccentricity", "type": "line", "y": ["ecc"], "ylabel": "-"},
            {"title": "Inclination / RAAN", "type": "line", "y": ["inc_deg", "raan_deg"], "ylabel": "deg"},
            {"title": "Inertial position", "type": "line", "y": ["r_N_x_km", "r_N_y_km", "r_N_z_km"], "ylabel": "km"},
        ]
        files.append(write_preview(ctx.output_dir / "preview.json", t, series, units, groups, ctx.preview_points,
                                   extra={"template": self.name, "title": scenario.name}))
        if ctx.render_plots:
            (ctx.output_dir / "plots").mkdir(exist_ok=True)
            plot = write_summary_plot(ctx.output_dir / "plots" / "summary.png", scenario.name, t, series,
                                      groups, units)
            if plot:
                files.append(plot)
        if h["viz_path"] is not None and h["viz_path"].exists():
            from .base import OutputFile

            files.append(OutputFile("vizard.bin", h["viz_path"], "application/octet-stream", "vizard"))

        e0 = el["energy"][0]
        metrics = {
            "simulated_time_s": float(t[-1]) if len(t) else 0.0,
            "initial_altitude_km": float(alt[0]),
            "final_altitude_km": float(alt[-1]),
            "min_altitude_km": float(alt.min()),
            "max_altitude_km": float(alt.max()),
            "initial_sma_km": float(el["sma"][0] / 1e3),
            "final_sma_km": float(el["sma"][-1] / 1e3),
            "delta_sma_km": float((el["sma"][-1] - el["sma"][0]) / 1e3),
            "final_ecc": float(el["ecc"][-1]),
            "final_inc_deg": float(np.degrees(el["inc"][-1])),
            "delta_raan_deg": float(np.degrees(np.unwrap(el["raan"])[-1] - el["raan"][0])),
            "period_s": float(scenario.orbit.period_s),
            "relative_energy_change": float((el["energy"][-1] - e0) / abs(e0)),
            "reentered": bool(reentered["flag"]),
            "reentry_time_s": reentered["t"],
        }
        if h["atmosphere"]:
            metrics.update({f"atmosphere_{k}": v for k, v in h["atmosphere"].items()})
        output_time = time.perf_counter() - t_out
        return SimResult(clean_metrics(metrics), files, sim_wall_time_s=wall, build_time_s=build_time,
                         output_time_s=output_time, num_samples=len(t))
