"""Safety shield: checks every action before the arm moves (TASKS.md 3.1).

It follows the planned path in a copy of the simulation and checks joint limits, speed and
acceleration, the workspace, the operator area, the height above the table, collisions of the arm
with the cell and with itself, a held part against the bins, and that nothing moves sideways near
the table or bins, except along the belt. Loose parts count where the robot last saw them, or where
the belt has taken them since. The limit on the number of actions in a job is in tools.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from workcell.kinematics import (
    ACCELERATION_FRACTION,
    LOOSE_PART,
    MAX_JOINT_ACCELERATION,
    MAX_JOINT_SPEED,
    SPEED_FRACTION,
    Kinematics,
    Trajectory,
)
from workcell.layout import (
    BELT_X,
    BIN_HALF_WIDTH,
    BIN_WALL,
    BIN_WALL_HEIGHT,
    BINS,
    CUBE_HALF_WIDTH,
    OPERATOR_X,
    OPERATOR_Y,
    PART_HALF_HEIGHT,
)

HELD_RADIUS = CUBE_HALF_WIDTH * 2**0.5  # a cube turned any way


@dataclass(frozen=True)
class Shield:
    """Checks every motion before the arm moves."""

    # Where the cup tip may go: (min, max) in meters.
    x: tuple[float, float] = (0.0, 0.76)
    y: tuple[float, float] = (-0.50, 0.50)
    z: tuple[float, float] = (0.0, 0.80)
    base_radius: float = 0.12  # keep the cup away from the robot's own base
    table_clearance: float = 0.005  # lowest point of the cup, or of the part it holds
    travel_clearance: float = 0.09  # below this, only vertical motion is allowed
    # Above the belt, the cup may also move low along the belt's direction: (min, max),
    # clear of the feeder and of the stop at the end.
    belt_x: tuple[float, float] = (BELT_X - 0.045, BELT_X + 0.045)
    belt_y: tuple[float, float] = (-0.36, 0.36)
    link_clearance: float = 0.08  # the rest of the arm above the table
    # The operator area, and how far the middle of the arm stays away from it.
    operator_x: tuple[float, float] = OPERATOR_X
    operator_y: tuple[float, float] = OPERATOR_Y
    arm_radius: float = 0.09

    def check(
        self, trajectory: Trajectory, kinematics: Kinematics, current_qpos: np.ndarray,
        load_height: float = 0.0, loose: Callable[[float], np.ndarray] | None = None,
    ) -> str | None:
        """Why this motion is unsafe, or None if it is safe.

        `load_height` is how far a held part hangs below the cup tip. `loose(time)` gives
        the centers of the loose parts, so many seconds after the start of the motion.
        """
        if np.abs(trajectory.qpos(0.0) - current_qpos).max() > 0.05:
            return "the motion does not start where the arm is"
        low_point = None
        # A part being lifted starts on the table: that is fine, but going lower is not.
        start_tip, _ = kinematics.forward(trajectory.qpos(0.0))
        lowest = min(self.table_clearance, start_tip[2] - load_height - 0.002)
        count = max(20, int(trajectory.duration / 0.02))
        times = np.linspace(0.0, trajectory.duration, count)
        often = np.linspace(0.0, trajectory.duration, 4 * count)  # or short jerks go unseen
        velocity = np.array([trajectory.qvel(time) for time in often])
        acceleration = np.abs(np.gradient(velocity, often, axis=0))
        if (acceleration > 1.05 * ACCELERATION_FRACTION * MAX_JOINT_ACCELERATION).any():
            too_hard = "a joint would speed up or brake too hard"
        else:
            too_hard = None
        # What is already this close at the start may stay so, or a part that lies against a bin or
        # under the cup would keep the arm from ever moving away.
        wall_gap = {name: max(BIN_HALF_WIDTH, min(BIN_HALF_WIDTH + HELD_RADIUS, np.abs(
            start_tip[:2] - bin_.center).max()) - 0.002) for name, bin_ in BINS.items()}
        below = start_tip - (0, 0, load_height)
        # The same for a part that stands on top of a bin's wall: up is fine, lower is not.
        wall_top = BIN_WALL_HEIGHT
        if BIN_WALL_HEIGHT - 0.004 < below[2] < BIN_WALL_HEIGHT:
            wall_top = below[2] - 0.001
        # Lifting a part straight up is fine, however close the others stand. They can lean on it,
        # but not be where it is, even if the camera or a guess about the belt says so.
        tips = np.array([kinematics.forward(q)[0] for q in trajectory.waypoints])
        lifting = load_height > 0 and below[2] < self.travel_clearance and (
            np.linalg.norm(tips[:, :2] - start_tip[:2], axis=1).max() < 0.005
            and (np.diff(tips[:, 2]) > -0.001).all())
        beside = 2.5 * CUBE_HALF_WIDTH if lifting else 0.0
        for time in times:
            qpos = trajectory.qpos(time)
            if not np.isfinite(qpos).all():
                return "the motion is not a valid set of joint angles"
            limits = kinematics.model.jnt_range[: len(qpos)]
            if (qpos < limits[:, 0]).any() or (qpos > limits[:, 1]).any():
                return "a joint would pass its limit"
            if (np.abs(trajectory.qvel(time)) > 1.02 * SPEED_FRACTION * MAX_JOINT_SPEED).any():
                return "a joint would move too fast"
            if kinematics.link_heights(qpos).min() < self.link_clearance:
                return "the arm would come too close to the table"
            tip, _ = kinematics.forward(qpos)
            for axis, value, (low, high) in zip("xyz", tip, (self.x, self.y, self.z)):
                if not low <= value <= high:
                    return f"the cup would leave the workspace ({axis} = {value:.2f} m)"
            if np.hypot(tip[0], tip[1]) < self.base_radius:
                return "the cup would hit the robot's base"
            if self.in_operator_area(kinematics.arm_points(qpos)):
                return "the arm would cross the operator area"
            parts = loose(time) if loose else np.empty((0, 3))
            if len(parts):
                away = np.linalg.norm(parts[:, :2] - start_tip[:2], axis=1)
                parts = parts[(away > beside)
                              & ((away > 0.03) | (below[2] > self.travel_clearance))]
            kinematics.set_parts(parts)
            hit = kinematics.touches(qpos)
            if hit:
                return f"the arm would hit {hit}"
            bottom = tip[2] - load_height
            if load_height and bottom < wall_top:
                for name, bin_ in BINS.items():
                    off = np.abs(tip[:2] - bin_.center).max()
                    if BIN_HALF_WIDTH - BIN_WALL - HELD_RADIUS < off < wall_gap[name]:
                        return f"the held part would hit the wall of bin {name}"
            # Parts may stand against each other, so only a clear overlap counts.
            if load_height and len(parts) and (
                    (np.linalg.norm(parts[:, :2] - tip[:2], axis=1) < 1.7 * CUBE_HALF_WIDTH)
                    & (bottom < parts[:, 2] + PART_HALF_HEIGHT - 0.002)).any():
                return f"the held part would hit {LOOSE_PART}"
            if bottom < lowest:
                return "the cup or its part would hit the table"
            if bottom < self.travel_clearance:
                if low_point is None:
                    low_point = tip[:2]
                elif np.linalg.norm(tip[:2] - low_point) > 0.015 and not (
                    abs(tip[0] - low_point[0]) < 0.005
                    and self._over_belt(tip) and self._over_belt(low_point)
                ):
                    return "the cup would move sideways too close to the table or bins"
        return too_hard

    def in_operator_area(self, points: np.ndarray) -> bool:
        """Whether an arm through these points would be over the operator area."""
        along = np.linspace(0, 1, 4)[:, None, None]
        points = (points[:-1] + along * (points[1:] - points[:-1])).reshape(-1, points.shape[1])
        (left, right), (near, far), r = self.operator_x, self.operator_y, self.arm_radius
        return bool(((points[:, 0] > left - r) & (points[:, 0] < right + r)
                     & (points[:, 1] > near - r) & (points[:, 1] < far + r)).any())

    def _over_belt(self, point: np.ndarray) -> bool:
        return (self.belt_x[0] <= point[0] <= self.belt_x[1]
                and self.belt_y[0] <= point[1] <= self.belt_y[1])
