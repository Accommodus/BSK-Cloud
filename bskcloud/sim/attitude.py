"""Template 2: reaction-wheel attitude control.

Adapted from Basilisk's ``scenarioAttitudeFeedbackRW`` example: a rigid
spacecraft with a reaction wheel cluster, simpleNav sensing, an attitude
guidance module (inertial3D / hillPoint / velocityPoint), attTrackingError,
mrpFeedback control and rwMotorTorque mapping.
"""

from __future__ import annotations

import math
import time

import numpy as np
from Basilisk.architecture import messaging
from Basilisk.fswAlgorithms import attTrackingError, hillPoint, inertial3D, mrpFeedback, rwMotorTorque, velocityPoint
from Basilisk.simulation import GravityGradientEffector, extForceTorque, reactionWheelStateEffector, simpleNav
from Basilisk.utilities import (
    SimulationBaseClass,
    fswSetupRW,
    macros,
    simHelpers,
    simIncludeGravBody,
    simIncludeRW,
    vizSupport,
)

from ..scenarios.models import AttitudeScenario
from .base import OutputFile, SimContext, SimResult, Template, run_chunked
from .bsk_common import initial_state, make_earth, make_spacecraft
from .outputs import clean_metrics, write_parquet, write_preview, write_summary_plot

DYN_TASK = "dynTask"
FSW_TASK = "fswTask"
LOG_TASK = "logTask"


def build_attitude_sim(sc: AttitudeScenario, ctx: SimContext):
    """Build the Basilisk simulation. Returns (sim, handles dict)."""
    spec = sc.simulation
    sc_sim = SimulationBaseClass.SimBaseClass()
    sc_sim.SetProgressBar(False)
    proc = sc_sim.CreateNewProcess("simProcess")
    # Higher task priority executes first: dynamics, then flight software.
    proc.addTask(sc_sim.CreateNewTask(DYN_TASK, macros.sec2nano(spec.step_s)), 100)
    proc.addTask(sc_sim.CreateNewTask(FSW_TASK, macros.sec2nano(sc.control.fsw_period_s)), 50)
    # Recorders run last so every sample sees this step's dynamics *and* FSW outputs.
    proc.addTask(sc_sim.CreateNewTask(LOG_TASK, macros.sec2nano(spec.log_interval_s)), 1)

    # --- spacecraft and gravity --------------------------------------------
    sc_obj = make_spacecraft(sc.spacecraft)
    sc_sim.AddModelToTask(DYN_TASK, sc_obj, 1)

    grav = simIncludeGravBody.gravBodyFactory()
    earth = make_earth(grav, False, ctx.output_dir)
    grav.addBodiesTo(sc_obj)
    mu = earth.mu

    # --- reaction wheels -----------------------------------------------------
    rw_spec = sc.reaction_wheels
    rw_factory = simIncludeRW.rwFactory()
    speeds = rw_spec.initial_speeds_rpm or [0.0] * rw_spec.num_wheels
    for axis, omega0 in zip(rw_spec.spin_axes(), speeds):
        kwargs = {"Omega": float(omega0), "RWModel": messaging.BalancedWheels}
        if rw_spec.model.startswith("Honeywell"):
            kwargs["maxMomentum"] = float(rw_spec.max_momentum_Nms)
        rw_factory.create(rw_spec.model, axis, **kwargs)
    num_rw = rw_factory.getNumOfDevices()
    rw_effector = reactionWheelStateEffector.ReactionWheelStateEffector()
    rw_effector.ModelTag = "RW_cluster"
    rw_factory.addToSpacecraft(sc_obj.ModelTag, rw_effector, sc_obj)
    sc_sim.AddModelToTask(DYN_TASK, rw_effector, 2)
    rw_list = list(rw_factory.rwList.values())

    # --- disturbances --------------------------------------------------------
    ext_torque = extForceTorque.ExtForceTorque()
    ext_torque.ModelTag = "externalDisturbance"
    ext_torque.extTorquePntB_B = [[x] for x in sc.disturbances.torque_Nm]
    sc_obj.addDynamicEffector(ext_torque)
    sc_sim.AddModelToTask(DYN_TASK, ext_torque)

    if sc.disturbances.gravity_gradient:
        gg = GravityGradientEffector.GravityGradientEffector()
        gg.ModelTag = sc_obj.ModelTag
        gg.addPlanetName(earth.planetName)
        sc_obj.addDynamicEffector(gg)
        sc_sim.AddModelToTask(DYN_TASK, gg)

    # --- sensing -------------------------------------------------------------
    nav = simpleNav.SimpleNav()
    nav.ModelTag = "SimpleNavigation"
    n = sc.navigation
    if any(x > 0 for x in (n.att_noise_deg, n.rate_noise_deg_s, n.pos_noise_m, n.vel_noise_m_s)):
        att_mrp = math.radians(n.att_noise_deg) / 4.0  # principal angle ~ 4|sigma|
        rate = math.radians(n.rate_noise_deg_s)
        sigmas = [n.pos_noise_m] * 3 + [n.vel_noise_m_s] * 3 + [att_mrp] * 3 + [rate] * 3 + [0.0] * 6
        p_matrix = np.diag(sigmas)
        nav.PMatrix = p_matrix.tolist()
        nav.walkBounds = [3.0 * s for s in sigmas]
    nav.RNGSeed = int(ctx.seed) & 0x7FFFFFFF
    sc_sim.AddModelToTask(DYN_TASK, nav)

    # --- flight software -----------------------------------------------------
    mode = sc.control.pointing_mode
    if mode == "inertial":
        guidance = inertial3D.inertial3D()
        guidance.sigma_R0N = list(sc.control.target_sigma_RN)
    elif mode == "nadir":
        guidance = hillPoint.hillPoint()
        guidance.transNavInMsg.subscribeTo(nav.transOutMsg)
    else:
        guidance = velocityPoint.velocityPoint()
        guidance.mu = mu
        guidance.transNavInMsg.subscribeTo(nav.transOutMsg)
    guidance.ModelTag = f"guidance_{mode}"
    sc_sim.AddModelToTask(FSW_TASK, guidance)

    att_err = attTrackingError.attTrackingError()
    att_err.ModelTag = "attErrorTracking"
    sc_sim.AddModelToTask(FSW_TASK, att_err)

    ctrl = mrpFeedback.mrpFeedback()
    ctrl.ModelTag = "mrpFeedback"
    ctrl.K = sc.control.K
    ctrl.P = sc.control.P
    ctrl.Ki = sc.control.Ki if sc.control.Ki is not None else -1.0
    ctrl.integralLimit = sc.control.integral_limit
    sc_sim.AddModelToTask(FSW_TASK, ctrl)

    rw_motor = rwMotorTorque.rwMotorTorque()
    rw_motor.ModelTag = "rwMotorTorque"
    rw_motor.controlAxes_B = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    sc_sim.AddModelToTask(FSW_TASK, rw_motor)

    # FSW configuration messages
    fswSetupRW.clearSetup()
    for rw in rw_list:
        fswSetupRW.create(simHelpers.EigenVector3d2np(rw.gsHat_B), rw.Js, rw.u_max)
    fsw_rw_msg = fswSetupRW.writeConfigMessage()

    veh_cfg = messaging.VehicleConfigMsgPayload()
    veh_cfg.ISCPntB_B = sc.spacecraft.inertia_matrix()
    veh_cfg_msg = messaging.VehicleConfigMsg().write(veh_cfg)

    # --- initial conditions ----------------------------------------------------
    r0, v0 = initial_state(sc.orbit, mu)
    sc_obj.hub.r_CN_NInit = r0
    sc_obj.hub.v_CN_NInit = v0
    sc_obj.hub.sigma_BNInit = [[x] for x in sc.initial_attitude.sigma_BN]
    sc_obj.hub.omega_BN_BInit = [[math.radians(x)] for x in sc.initial_attitude.omega_BN_B_deg_s]

    # --- message connections -----------------------------------------------------
    nav.scStateInMsg.subscribeTo(sc_obj.scStateOutMsg)
    att_err.attNavInMsg.subscribeTo(nav.attOutMsg)
    att_err.attRefInMsg.subscribeTo(guidance.attRefOutMsg)
    ctrl.guidInMsg.subscribeTo(att_err.attGuidOutMsg)
    ctrl.vehConfigInMsg.subscribeTo(veh_cfg_msg)
    ctrl.rwParamsInMsg.subscribeTo(fsw_rw_msg)
    ctrl.rwSpeedsInMsg.subscribeTo(rw_effector.rwSpeedOutMsg)
    rw_motor.rwParamsInMsg.subscribeTo(fsw_rw_msg)
    rw_motor.vehControlInMsg.subscribeTo(ctrl.cmdTorqueOutMsg)
    rw_effector.rwMotorCmdInMsg.subscribeTo(rw_motor.rwMotorTorqueOutMsg)

    # --- logging ---------------------------------------------------------------
    log_ns = macros.sec2nano(spec.log_interval_s)
    logs = {
        "att_err": att_err.attGuidOutMsg.recorder(log_ns),
        "state": sc_obj.scStateOutMsg.recorder(log_ns),
        "rw_speed": rw_effector.rwSpeedOutMsg.recorder(log_ns),
        "cmd_torque": ctrl.cmdTorqueOutMsg.recorder(log_ns),
        "nav_att": nav.attOutMsg.recorder(log_ns),
    }
    rw_logs = [rw_effector.rwOutMsgs[i].recorder(log_ns) for i in range(num_rw)]
    for rec in list(logs.values()) + rw_logs:
        sc_sim.AddModelToTask(LOG_TASK, rec)

    viz_path = None
    if spec.vizard:
        viz_dt = max(spec.log_interval_s, spec.step_s)
        proc.addTask(sc_sim.CreateNewTask("vizTask", macros.sec2nano(viz_dt)), 5)
        viz_path = ctx.output_dir / "vizard.bin"
        viz = vizSupport.enableUnityVisualization(sc_sim, "vizTask", sc_obj, saveFile=str(viz_path),
                                                  rwEffectorList=rw_effector)
        viz.settings.spacecraftCSon = 1

    handles = {
        "logs": logs,
        "rw_logs": rw_logs,
        "rw_list": rw_list,
        "num_rw": num_rw,
        "viz_path": viz_path,
        "grav": grav,
        "keep": [sc_obj, rw_effector, ext_torque, nav, guidance, att_err, ctrl, rw_motor, fsw_rw_msg, veh_cfg_msg],
    }
    return sc_sim, handles


def settling_time(t: np.ndarray, err: np.ndarray, threshold: float):
    """Earliest time after which the error stays below ``threshold`` (None if it never settles)."""
    above = np.where(err >= threshold)[0]
    if len(above) == 0:
        return float(t[0])
    last = above[-1]
    if last == len(err) - 1:
        return None
    return float(t[last + 1])


class AttitudeTemplate(Template):
    name = "attitude_rw"

    def run(self, scenario: AttitudeScenario, ctx: SimContext) -> SimResult:
        t_build = time.perf_counter()
        sc_sim, h = build_attitude_sim(scenario, ctx)
        sc_sim.InitializeSimulation()
        build_time = time.perf_counter() - t_build

        duration_ns = macros.sec2nano(scenario.simulation.duration_s)
        wall = run_chunked(sc_sim, duration_ns, ctx, chunks=50)

        t_out = time.perf_counter()
        logs, num_rw = h["logs"], h["num_rw"]
        t = logs["att_err"].times() * macros.NANO2SEC
        sigma_br = np.asarray(logs["att_err"].sigma_BR)
        omega_br = np.degrees(np.asarray(logs["att_err"].omega_BR_B))
        sigma_bn = np.asarray(logs["state"].sigma_BN)
        omega_bn = np.degrees(np.asarray(logs["state"].omega_BN_B))
        r_n = np.asarray(logs["state"].r_BN_N) / 1e3
        wheel_rpm = np.asarray(logs["rw_speed"].wheelSpeeds)[:, :num_rw] / macros.RPM
        u_cmd = np.asarray(logs["cmd_torque"].torqueRequestBody)
        u_rw = np.column_stack([np.asarray(rl.u_current) for rl in h["rw_logs"]])
        err_deg = np.degrees(4.0 * np.arctan(np.linalg.norm(sigma_br, axis=1)))

        columns = {"t_s": t, "pointing_error_deg": err_deg}
        for i, ax in enumerate("123"):
            columns[f"sigma_BR_{ax}"] = sigma_br[:, i]
        for i, ax in enumerate("xyz"):
            columns[f"omega_BR_{ax}_deg_s"] = omega_br[:, i]
        for i, ax in enumerate("123"):
            columns[f"sigma_BN_{ax}"] = sigma_bn[:, i]
        for i, ax in enumerate("xyz"):
            columns[f"omega_BN_{ax}_deg_s"] = omega_bn[:, i]
        for i in range(num_rw):
            columns[f"rw{i + 1}_speed_rpm"] = wheel_rpm[:, i]
        for i in range(num_rw):
            columns[f"rw{i + 1}_torque_Nm"] = u_rw[:, i]
        for i, ax in enumerate("xyz"):
            columns[f"torque_cmd_{ax}_Nm"] = u_cmd[:, i]
        for i, ax in enumerate("xyz"):
            columns[f"r_N_{ax}_km"] = r_n[:, i]

        units = {k: "" for k in columns}
        units.update({"t_s": "s", "pointing_error_deg": "deg"})
        for k in columns:
            if k.endswith("_deg_s"):
                units[k] = "deg/s"
            elif k.endswith("_rpm"):
                units[k] = "rpm"
            elif k.endswith("_Nm"):
                units[k] = "Nm"
            elif k.endswith("_km"):
                units[k] = "km"
            elif k.startswith("sigma_"):
                units[k] = "MRP"

        files = [write_parquet(columns, ctx.output_dir / "telemetry.parquet",
                               metadata={"job_id": ctx.job_id, "template": self.name, "seed": ctx.seed,
                                         "scenario": scenario.model_dump(mode="json")}, units=units)]
        series = {k: v for k, v in columns.items() if k != "t_s"}
        rw_speed_keys = [f"rw{i + 1}_speed_rpm" for i in range(num_rw)]
        rw_torque_keys = [f"rw{i + 1}_torque_Nm" for i in range(num_rw)]
        groups = [
            {"title": "Pointing error", "type": "line", "y": ["pointing_error_deg"], "ylabel": "deg", "log": True},
            {"title": "Attitude error (MRP sigma_BR)", "type": "line", "y": ["sigma_BR_1", "sigma_BR_2", "sigma_BR_3"],
             "ylabel": "-"},
            {"title": "Rate tracking error", "type": "line",
             "y": ["omega_BR_x_deg_s", "omega_BR_y_deg_s", "omega_BR_z_deg_s"], "ylabel": "deg/s"},
            {"title": "Reaction wheel speeds", "type": "line", "y": rw_speed_keys, "ylabel": "rpm"},
            {"title": "Reaction wheel motor torques", "type": "line", "y": rw_torque_keys, "ylabel": "Nm"},
            {"title": "Commanded body torque", "type": "line",
             "y": ["torque_cmd_x_Nm", "torque_cmd_y_Nm", "torque_cmd_z_Nm"], "ylabel": "Nm"},
            {"title": "Body rates", "type": "line", "y": ["omega_BN_x_deg_s", "omega_BN_y_deg_s", "omega_BN_z_deg_s"],
             "ylabel": "deg/s"},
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
            files.append(OutputFile("vizard.bin", h["viz_path"], "application/octet-stream", "vizard"))

        # --- summary metrics --------------------------------------------------
        rw_list = h["rw_list"]
        omega_max_rpm = np.array([rw.Omega_max / macros.RPM for rw in rw_list])
        u_max = np.array([rw.u_max for rw in rw_list])
        js = np.array([rw.Js for rw in rw_list])
        h_wheel = np.abs(wheel_rpm * macros.RPM) * js  # Nms per wheel
        cap = scenario.reaction_wheels.effective_max_momentum_Nms
        n_tail = max(1, len(t) // 10)
        torque_sat = np.any(np.abs(u_rw) >= 0.99 * u_max, axis=1)
        speed_sat = np.any(np.abs(wheel_rpm) >= 0.99 * omega_max_rpm, axis=0)
        thr = scenario.control.settle_threshold_deg
        metrics = {
            "simulated_time_s": float(t[-1]) if len(t) else 0.0,
            "initial_pointing_error_deg": float(err_deg[0]),
            "final_pointing_error_deg": float(err_deg[-1]),
            "max_pointing_error_deg": float(err_deg.max()),
            "rms_pointing_error_tail_deg": float(np.sqrt(np.mean(err_deg[-n_tail:] ** 2))),
            "settling_time_s": settling_time(t, err_deg, thr),
            "settle_threshold_deg": thr,
            "final_rate_error_deg_s": float(np.linalg.norm(omega_br[-1])),
            "max_wheel_speed_rpm": float(np.abs(wheel_rpm).max()),
            "final_wheel_speeds_rpm": [float(x) for x in wheel_rpm[-1]],
            "max_wheel_momentum_Nms": float(h_wheel.max()),
            "max_wheel_momentum_frac": float(h_wheel.max() / cap) if cap > 0 else None,
            "wheel_speed_saturated": bool(speed_sat.any()),
            "torque_saturation_frac": float(torque_sat.mean()),
            "wheel_saturated": bool(speed_sat.any() or h_wheel.max() >= 0.99 * cap),
            "max_cmd_torque_Nm": float(np.linalg.norm(u_cmd, axis=1).max()),
            "num_wheels": int(num_rw),
            "pointing_mode": scenario.control.pointing_mode,
        }
        output_time = time.perf_counter() - t_out
        return SimResult(clean_metrics(metrics), files, sim_wall_time_s=wall, build_time_s=build_time,
                         output_time_s=output_time, num_samples=len(t))
