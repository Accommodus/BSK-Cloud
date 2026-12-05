"""Reference: Basilisk's ``scenarioAttitudeFeedbackRW`` example, rebuilt standalone.

This follows the structure of the upstream example (examples/scenarioAttitudeFeedbackRW.py,
default case: three Honeywell HR16 wheels, balanced wheels, no voltage I/O,
inertial pointing, MRP feedback with K=3.5, P=30 and no integral term), using
Basilisk modules directly and nothing from ``bskcloud``. The BSK-Cloud
``attitude_rw`` template must reproduce its trajectories.

Run standalone to print the final state:  python tests/reference/attitude_feedback_rw_reference.py
"""

from __future__ import annotations

import numpy as np
from Basilisk.architecture import messaging
from Basilisk.fswAlgorithms import attTrackingError, inertial3D, mrpFeedback, rwMotorTorque
from Basilisk.simulation import extForceTorque, reactionWheelStateEffector, simpleNav, spacecraft
from Basilisk.utilities import (
    SimulationBaseClass, fswSetupRW, macros, orbitalMotion, simHelpers, simIncludeGravBody, simIncludeRW,
)

# Upstream example values.
INERTIA = [900.0, 0.0, 0.0, 0.0, 800.0, 0.0, 0.0, 0.0, 600.0]
MASS = 750.0
SIGMA_BN0 = [0.1, 0.2, -0.3]
OMEGA_BN0_RAD_S = [0.001, -0.01, 0.03]
WHEEL_SPEEDS_RPM = [100.0, 200.0, 300.0]
ORBIT = {"a_km": 10000.0, "e": 0.01, "i_deg": 33.3, "Omega_deg": 48.2, "omega_deg": 347.8, "f_deg": 85.3}
K, P = 3.5, 30.0


def run_reference(duration_s: float = 600.0, dt_s: float = 0.1, log_dt_s: float = 1.0) -> dict[str, np.ndarray]:
    sim = SimulationBaseClass.SimBaseClass()
    sim.SetProgressBar(False)
    proc = sim.CreateNewProcess("simProcess")
    task = "simTask"
    proc.addTask(sim.CreateNewTask(task, macros.sec2nano(dt_s)))

    sc = spacecraft.Spacecraft()
    sc.ModelTag = "bsk-Sat"
    sc.hub.mHub = MASS
    sc.hub.r_BcB_B = [[0.0], [0.0], [0.0]]
    sc.hub.IHubPntBc_B = simHelpers.np2EigenMatrix3d(INERTIA)
    sim.AddModelToTask(task, sc, 1)

    grav = simIncludeGravBody.gravBodyFactory()
    earth = grav.createEarth()
    earth.isCentralBody = True
    mu = earth.mu
    grav.addBodiesTo(sc)

    rw_factory = simIncludeRW.rwFactory()
    for axis, omega in zip(([1, 0, 0], [0, 1, 0], [0, 0, 1]), WHEEL_SPEEDS_RPM):
        rw_factory.create("Honeywell_HR16", axis, maxMomentum=50.0, Omega=omega, RWModel=messaging.BalancedWheels)
    rw_effector = reactionWheelStateEffector.ReactionWheelStateEffector()
    rw_effector.ModelTag = "RW_cluster"
    rw_factory.addToSpacecraft(sc.ModelTag, rw_effector, sc)
    sim.AddModelToTask(task, rw_effector, 2)

    ext = extForceTorque.ExtForceTorque()
    ext.ModelTag = "externalDisturbance"
    sc.addDynamicEffector(ext)
    sim.AddModelToTask(task, ext)

    nav = simpleNav.SimpleNav()
    nav.ModelTag = "SimpleNavigation"
    sim.AddModelToTask(task, nav)

    guidance = inertial3D.inertial3D()
    guidance.ModelTag = "inertial3D"
    guidance.sigma_R0N = [0.0, 0.0, 0.0]
    sim.AddModelToTask(task, guidance)

    att_err = attTrackingError.attTrackingError()
    att_err.ModelTag = "attErrorInertial3D"
    sim.AddModelToTask(task, att_err)

    ctrl = mrpFeedback.mrpFeedback()
    ctrl.ModelTag = "mrpFeedback"
    ctrl.K = K
    ctrl.Ki = -1.0  # no integral feedback
    ctrl.P = P
    ctrl.integralLimit = 2.0 / ctrl.Ki * 0.1
    sim.AddModelToTask(task, ctrl)

    motor = rwMotorTorque.rwMotorTorque()
    motor.ModelTag = "rwMotorTorque"
    motor.controlAxes_B = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    sim.AddModelToTask(task, motor)

    log_ns = macros.sec2nano(log_dt_s)
    err_log = att_err.attGuidOutMsg.recorder(log_ns)
    speed_log = rw_effector.rwSpeedOutMsg.recorder(log_ns)
    torque_log = ctrl.cmdTorqueOutMsg.recorder(log_ns)
    for rec in (err_log, speed_log, torque_log):
        sim.AddModelToTask(task, rec)

    veh = messaging.VehicleConfigMsgPayload()
    veh.ISCPntB_B = INERTIA
    veh_msg = messaging.VehicleConfigMsg().write(veh)

    fswSetupRW.clearSetup()
    for rw in rw_factory.rwList.values():
        fswSetupRW.create(simHelpers.EigenVector3d2np(rw.gsHat_B), rw.Js, 0.2)
    rw_param_msg = fswSetupRW.writeConfigMessage()

    oe = orbitalMotion.ClassicElements()
    oe.a = ORBIT["a_km"] * 1000.0
    oe.e = ORBIT["e"]
    oe.i = ORBIT["i_deg"] * macros.D2R
    oe.Omega = ORBIT["Omega_deg"] * macros.D2R
    oe.omega = ORBIT["omega_deg"] * macros.D2R
    oe.f = ORBIT["f_deg"] * macros.D2R
    r_n, v_n = orbitalMotion.elem2rv(mu, oe)
    sc.hub.r_CN_NInit = r_n
    sc.hub.v_CN_NInit = v_n
    sc.hub.sigma_BNInit = [[x] for x in SIGMA_BN0]
    sc.hub.omega_BN_BInit = [[x] for x in OMEGA_BN0_RAD_S]

    nav.scStateInMsg.subscribeTo(sc.scStateOutMsg)
    att_err.attNavInMsg.subscribeTo(nav.attOutMsg)
    att_err.attRefInMsg.subscribeTo(guidance.attRefOutMsg)
    ctrl.guidInMsg.subscribeTo(att_err.attGuidOutMsg)
    ctrl.vehConfigInMsg.subscribeTo(veh_msg)
    ctrl.rwParamsInMsg.subscribeTo(rw_param_msg)
    ctrl.rwSpeedsInMsg.subscribeTo(rw_effector.rwSpeedOutMsg)
    motor.rwParamsInMsg.subscribeTo(rw_param_msg)
    motor.vehControlInMsg.subscribeTo(ctrl.cmdTorqueOutMsg)
    rw_effector.rwMotorCmdInMsg.subscribeTo(motor.rwMotorTorqueOutMsg)

    sim.InitializeSimulation()
    sim.ConfigureStopTime(macros.sec2nano(duration_s))
    sim.ExecuteSimulation()

    return {
        "t_s": err_log.times() * macros.NANO2SEC,
        "sigma_BR": np.asarray(err_log.sigma_BR),
        "omega_BR_B": np.asarray(err_log.omega_BR_B),
        "wheel_speeds_rpm": np.asarray(speed_log.wheelSpeeds)[:, :3] / macros.RPM,
        "torque_cmd_Nm": np.asarray(torque_log.torqueRequestBody),
    }


if __name__ == "__main__":
    ref = run_reference()
    print("final t        ", ref["t_s"][-1])
    print("final sigma_BR ", ref["sigma_BR"][-1])
    print("final speeds   ", ref["wheel_speeds_rpm"][-1], "rpm")
