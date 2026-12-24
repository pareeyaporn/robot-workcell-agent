"""Forward and inverse kinematics, and smooth trajectories (TASKS.md 1.3).

Nothing here moves the robot: these functions only compute joint angles and paths.
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import mujoco
import numpy as np

from workcell.layout import (
    PART_HALF_HEIGHT,
    Numbers,
)

N_JOINTS = 7
# Franka's published limits for the Panda, and the fraction of them we allow ourselves.
MAX_JOINT_SPEED = np.array([2.175, 2.175, 2.175, 2.175, 2.61, 2.61, 2.61])  # rad/s
MAX_JOINT_ACCELERATION = np.array([15.0, 7.5, 10.0, 12.5, 15.0, 20.0, 20.0])  # rad/s^2
SPEED_FRACTION = 0.5
ACCELERATION_FRACTION = 0.4

# A comfortable elbow-up posture that solutions are drawn toward.
NOMINAL_QPOS = np.array([0.0, 0.2, 0.0, -2.1, 0.0, 2.3, -0.7853])


LOOSE_PART = "a loose part"


@dataclass(frozen=True)
class IKSolution:
    """Joint angles for a cup position, and how far off they are."""

    qpos: np.ndarray
    ok: bool
    position_error: float  # meters
    angle_error: float  # radians


class Kinematics:
    """Kinematics of the arm, computed on a private copy of the simulation state."""

    POSITION_TOLERANCE = 0.0005
    ANGLE_TOLERANCE = 0.005
    CLEARANCE = 0.01  # meters between the arm and anything else that count as touching
    SELF_CLEARANCE = 0.005  # the same between two of its links
    PART_CORE = 0.02  # radius of what is solid in every part, however it is turned

    def __init__(self, model: mujoco.MjModel):
        self.source = model  # the cell's own model, to notice a new scene
        self.model = model = copy.copy(model)
        self._arm = {g for g in range(model.ngeom) if model.body_rootid[model.geom_bodyid[g]]
                     == model.body("link0").id and model.geom_bodyid[g] != model.body("link0").id}
        for geom in range(model.ngeom):
            body = model.body(model.geom_bodyid[geom]).name
            if body.startswith("part_"):  # nobody here knows where the parts are: see set_parts
                model.geom_contype[geom] = model.geom_conaffinity[geom] = 0
            elif geom in self._arm and body != "suction_cup":
                model.geom_margin[geom] = self.CLEARANCE
        self._parts = []  # stand-ins, to put where the robot believes that parts are
        for body in range(model.nbody):
            if model.body(body).name.startswith("part_"):
                geom = model.body_geomadr[body]
                model.geom_type[geom] = mujoco.mjtGeom.mjGEOM_CYLINDER
                model.geom_size[geom] = (self.PART_CORE, PART_HALF_HEIGHT, 0)
                model.geom_rbound[geom] = np.hypot(self.PART_CORE, PART_HALF_HEIGHT)
                model.geom_aabb[geom] = [0, 0, 0, self.PART_CORE, self.PART_CORE, PART_HALF_HEIGHT]
                self._parts.append((geom, model.jnt_qposadr[model.body_jntadr[body]]))
        self._data = mujoco.MjData(model)
        self._tip = model.site("cup_tip").id
        margin = 0.02
        self.lower = model.jnt_range[:N_JOINTS, 0] + margin
        self.upper = model.jnt_range[:N_JOINTS, 1] - margin
        self._links = [model.body(f"link{i}").id for i in range(2, 8)]
        self._links.append(model.body("attachment").id)

    def forward(self, qpos: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Position of the cup tip, and its rotation matrix (z points out of the cup)."""
        self._data.qpos[:N_JOINTS] = qpos
        mujoco.mj_kinematics(self.model, self._data)
        site = self._data.site(self._tip)
        return site.xpos.copy(), site.xmat.reshape(3, 3).copy()

    def link_heights(self, qpos: np.ndarray) -> np.ndarray:
        """Height of each joint frame above the table."""
        self.forward(qpos)
        return self._data.xpos[self._links, 2].copy()

    def arm_points(self, qpos: np.ndarray) -> np.ndarray:
        """Points along the arm from its shoulder to the cup tip, for knowing what it hides."""
        tip, _ = self.forward(qpos)
        return np.vstack([self._data.xpos[self._links], tip])

    def set_parts(self, centers: np.ndarray) -> None:
        """Where the robot believes that loose parts are, for `touches`. Empty for none."""
        for i, (geom, address) in enumerate(self._parts):
            here = i < len(centers)
            self.model.geom_contype[geom] = self.model.geom_conaffinity[geom] = here
            if here:
                self._data.qpos[address:address + 7] = [*centers[i], 1, 0, 0, 0]

    def touches(self, qpos: np.ndarray) -> str | None:
        """What the arm would hit with these joint angles, if anything. Loose parts only count
        where `set_parts` put them, and a part in the cup is not included."""
        self.forward(qpos)
        mujoco.mj_collision(self.model, self._data)
        for contact in self._data.contact[: self._data.ncon]:
            others = [g for g in contact.geom if g not in self._arm]
            if len(others) == 2 or not others and contact.dist > self.SELF_CLEARANCE:
                continue
            if not others:
                return "itself"
            body = self.model.body(self.model.geom_bodyid[others[0]]).name
            if body == "link0":
                return "its own base"
            if body.startswith("part_"):
                return LOOSE_PART
            if body.startswith("bin_"):
                return "bin " + body[4:] if body != "bin_reject" else "the reject bin"
            name = self.model.geom(others[0]).name
            return "the table" if name == "table" else "the belt or its frame"
        return None

    def camera_pose(self, camera: str, qpos: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Position of a camera, and the direction it looks in, for given joint angles."""
        self.forward(qpos)
        mujoco.mj_camlight(self.model, self._data)
        view = self._data.camera(camera)
        return view.xpos.copy(), -view.xmat.reshape(3, 3)[:, 2]

    def inverse(
        self, position: Numbers, yaw: float | None = None, start: np.ndarray | None = None,
        keep_posture: bool = False,
    ) -> IKSolution:
        """Joint angles that put the cup tip at `position`, pointing straight down.

        Uses damped least squares. `yaw` is the direction of the cup's x axis; leave it
        out when it does not matter, which makes more targets reachable. `start` is
        tried first, so that nearby targets get nearby solutions. With `keep_posture`, the
        elbow stays where it is in `start` and is not drawn to its usual place, and the answer
        is more exact: along a path, small errors from point to point would be jerks.
        """
        position = np.asarray(position, dtype=float)
        nominal = NOMINAL_QPOS.copy()
        nominal[0] = np.clip(np.arctan2(position[1], position[0]), self.lower[0], self.upper[0])
        starts = [] if start is None else [np.asarray(start, dtype=float)]
        starts.append(nominal)
        for turn in (-1.5, 1.5):  # other wrist angles, for yaws near a joint limit
            other = nominal.copy()
            other[6] += turn
            starts.append(other)
        best: IKSolution | None = None
        for guess in starts:
            solution = self._descend(position, yaw, guess, guess if keep_posture else nominal,
                                     exact=keep_posture)
            if solution.ok:
                return solution
            if best is None or solution.position_error < best.position_error:
                best = solution
        assert best is not None  # there is always at least one guess
        return best

    def postures(self, position: Numbers, near: np.ndarray, count: int = 80) -> list[np.ndarray]:
        """Other joint angles that put the cup tip there, the ones closest to `near` first.

        Close to its own base the arm has to fold in ways that `inverse` does not try.
        """
        guesses = np.random.default_rng(0).uniform(self.lower, self.upper, (count, N_JOINTS))
        found = [self._descend(np.asarray(position, dtype=float), None, g, g) for g in guesses]
        return sorted((s.qpos for s in found if s.ok), key=lambda q: np.abs(q - near).max())

    def _descend(self, position: Numbers, yaw: float | None, guess: np.ndarray, nominal: np.ndarray,
                 exact: bool = False,
                 iterations: int = 150) -> IKSolution:
        qpos = np.clip(guess, self.lower, self.upper)
        jac_pos = np.zeros((3, self.model.nv))
        jac_rot = np.zeros((3, self.model.nv))
        fine = 0.05 if exact else 1.0
        rows = 2 if yaw is None else 3  # a free yaw leaves only the tilt to correct
        for _ in range(iterations):
            tip, rotation = self.forward(qpos)
            to_target = position - tip
            if yaw is None:
                turn = np.cross(rotation[:, 2], [0.0, 0.0, -1.0])
            else:
                turn = 0.5 * np.cross(rotation, _pointing_down(yaw), axis=0).sum(axis=1)
            distance = float(np.linalg.norm(to_target))
            angle = float(np.linalg.norm(turn))
            facing_down = rotation[2, 2] < 0
            if (distance < fine * self.POSITION_TOLERANCE
                    and angle < fine * self.ANGLE_TOLERANCE and facing_down):
                return IKSolution(qpos, True, distance, angle)
            mujoco.mj_comPos(self.model, self._data)
            mujoco.mj_jacSite(self.model, self._data, jac_pos, jac_rot, self._tip)
            jac = np.vstack([jac_pos[:, :N_JOINTS], jac_rot[:rows, :N_JOINTS]])
            error = np.concatenate([to_target, turn[:rows]])
            damped = jac.T @ np.linalg.inv(jac @ jac.T + 1e-4 * np.eye(len(error)))
            # Leftover freedom goes to staying near the nominal posture.
            posture = (np.eye(N_JOINTS) - damped @ jac) @ (0.1 * (nominal - qpos))
            step = damped @ error + posture
            step *= min(1.0, 0.3 / max(np.abs(step).max(), 1e-9))
            qpos = np.clip(qpos + step, self.lower, self.upper)
        close = distance < self.POSITION_TOLERANCE and angle < self.ANGLE_TOLERANCE
        return IKSolution(qpos, bool(close and facing_down), distance, angle)

    def straight_path(self, start_qpos: np.ndarray, position: Numbers) -> np.ndarray | None:
        """Joint waypoints that move the cup tip in a straight line, or None if blocked."""
        start, _ = self.forward(start_qpos)
        position = np.asarray(position, dtype=float)
        count = max(2, int(np.ceil(np.linalg.norm(position - start) / 0.01)) + 1)
        path = [np.asarray(start_qpos, dtype=float)]
        for fraction in np.linspace(0, 1, count)[1:]:
            solution = self.inverse(start + fraction * (position - start), start=path[-1],
                                    keep_posture=True)
            # A jump means the solver switched posture, which is not a straight move.
            if not solution.ok or np.abs(solution.qpos - path[-1]).max() > 0.3:
                return None
            path.append(solution.qpos)
        return np.array(path)


def _pointing_down(yaw: float) -> np.ndarray:
    c, s = np.cos(yaw), np.sin(yaw)
    return np.array([[c, s, 0.0], [s, -c, 0.0], [0.0, 0.0, -1.0]])


class Trajectory:
    """A smooth, timed motion through joint waypoints, starting and ending at rest.

    Progress follows a minimum-jerk profile. The duration is the shortest that respects
    our joint speed and acceleration limits, stretched if `min_duration` asks for more.
    """

    def __init__(self, waypoints: Sequence[np.ndarray] | np.ndarray, min_duration: float = 0.0):
        self.waypoints = np.atleast_2d(np.asarray(waypoints, dtype=float))
        self._slopes = np.gradient(self.waypoints, axis=0) if len(self.waypoints) > 1 else None
        # Peak speed scales with 1/T and peak acceleration with 1/T^2.
        fractions = np.linspace(0, 1, 401)
        points = np.array([self._at_fraction(f) for f in fractions])
        speed = np.gradient(points, fractions, axis=0)
        acceleration = np.gradient(speed, fractions, axis=0)
        self.duration = float(max(
            min_duration,
            0.05,
            (np.abs(speed).max(axis=0) / (SPEED_FRACTION * MAX_JOINT_SPEED)).max(),
            np.sqrt((np.abs(acceleration).max(axis=0)
                     / (ACCELERATION_FRACTION * MAX_JOINT_ACCELERATION)).max()),
        ))

    def _at_fraction(self, fraction: float) -> np.ndarray:
        if self._slopes is None:
            return self.waypoints[0]
        progress = float(minimum_jerk(fraction))
        return _interpolate(self.waypoints, self._slopes, progress)

    def qpos(self, time: float) -> np.ndarray:
        return self._at_fraction(time / self.duration)

    def qvel(self, time: float) -> np.ndarray:
        dt = 1e-3
        before, after = max(time - dt, 0.0), min(time + dt, self.duration)
        if after <= before:
            return np.zeros(N_JOINTS)
        return (self.qpos(after) - self.qpos(before)) / (after - before)


class TimedTrajectory(Trajectory):
    """A motion through waypoints that are evenly spaced in time, for tracking the belt."""

    def __init__(self, waypoints: np.ndarray, duration: float):
        self.waypoints = np.asarray(waypoints, dtype=float)
        self._slopes: np.ndarray = np.asarray(np.gradient(self.waypoints, axis=0))
        self.duration = duration

    def _at_fraction(self, fraction: float) -> np.ndarray:
        return _interpolate(self.waypoints, self._slopes, min(max(fraction, 0.0), 1.0))


def _interpolate(points: np.ndarray, slopes: np.ndarray, fraction: float) -> np.ndarray:
    """A smooth curve (cubic Hermite) through evenly spaced points."""
    along = fraction * (len(points) - 1)
    i = min(int(along), len(points) - 2)
    t = along - i
    return (
        (2 * t**3 - 3 * t**2 + 1) * points[i] + (t**3 - 2 * t**2 + t) * slopes[i]
        + (-2 * t**3 + 3 * t**2) * points[i + 1] + (t**3 - t**2) * slopes[i + 1]
    )


def minimum_jerk(fraction: Any) -> Any:
    """Smooth progress from 0 to 1, starting and ending at rest."""
    f = np.clip(fraction, 0.0, 1.0)
    return f**3 * (10 - 15 * f + 6 * f**2)


@dataclass(frozen=True)
class BeltCatch:
    """Cup motion that meets a part on the belt, rides along with it, and lifts it.

    Times are measured from the start of the motion. The cup starts at rest at
    `hover`, moves at belt speed when it touches the part, and ends at rest.
    """

    x: float
    contact_y: float  # where the cup touches the part
    speed: float  # belt speed, m/s
    contact_z: float
    hover_z: float
    lift_z: float
    part_y: float | None = None  # where the part is at that moment, if not under the cup

    DESCENT = 1.0  # seconds
    DWELL = 0.15
    LIFT = 0.9
    RAMP = 0.5  # time to reach belt speed, and to stop again

    @property
    def duration(self) -> float:
        return self.DESCENT + self.DWELL + self.LIFT

    def _travel(self, time: Any) -> Any:
        """Distance moved along the belt since the start."""
        # The integral of a speed that rises and falls smoothly (smoothstep).
        def ramp(t: Any) -> Any:
            f = np.clip(t / self.RAMP, 0.0, 1.0)
            return self.RAMP * (f**3 - f**4 / 2) + np.maximum(t - self.RAMP, 0.0)

        return self.speed * (ramp(time) - ramp(time - (self.duration - self.RAMP)))

    def tip(self, time: Any) -> np.ndarray:
        """Cup tip position at a time (or array of times)."""
        time = np.asarray(time, dtype=float)
        y = self.contact_y + self._travel(time) - self._travel(self.DESCENT)
        down = minimum_jerk(time / self.DESCENT)
        up = minimum_jerk((time - self.DESCENT - self.DWELL) / self.LIFT)
        z = (self.hover_z + (self.contact_z - self.hover_z) * down
             + (self.lift_z - self.contact_z) * up)
        return np.stack([np.full_like(y, self.x), y, z], axis=-1)

    @property
    def hover(self) -> np.ndarray:
        return self.tip(0.0)

    def trajectory(self, kinematics: Kinematics, start: np.ndarray) -> TimedTrajectory | None:
        """Joint motion for this catch, or None if the arm cannot follow it."""
        path: list[np.ndarray] = []
        for tip in self.tip(np.linspace(0, self.duration, 104)):
            solution = kinematics.inverse(tip, start=path[-1] if path else start, keep_posture=True)
            if not solution.ok or (path and np.abs(solution.qpos - path[-1]).max() > 0.3):
                return None
            path.append(solution.qpos)
        return TimedTrajectory(np.array(path), self.duration)
