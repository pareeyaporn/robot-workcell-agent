"""Safety shield: checks every action before the arm moves (TASKS.md 3.1).

This first version checks the planned path: joint limits, speed, workspace, height above
the table, and no sideways motion near the table or bins, except along the belt. Collision
prediction, the operator area and the action budget come in Week 3.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from workcell.kinematics import MAX_JOINT_SPEED, SPEED_FRACTION, Kinematics, Trajectory
from workcell.layout import BELT_X


@dataclass(frozen=True)
class Shield:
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

    def check(
        self, trajectory: Trajectory, kinematics: Kinematics, current_qpos: np.ndarray,
        load_height: float = 0.0,
    ) -> str | None:
        """Why this motion is unsafe, or None if it is safe.

        `load_height` is how far a held part hangs below the cup tip.
        """
        if np.abs(trajectory.qpos(0.0) - current_qpos).max() > 0.05:
            return "the motion does not start where the arm is"
        low_point = None
        # A part being lifted starts on the table: that is fine, but going lower is not.
        start_tip, _ = kinematics.forward(trajectory.qpos(0.0))
        lowest = min(self.table_clearance, start_tip[2] - load_height - 0.002)
        count = max(20, int(trajectory.duration / 0.02))
        for time in np.linspace(0.0, trajectory.duration, count):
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
            bottom = tip[2] - load_height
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
        return None

    def _over_belt(self, point: np.ndarray) -> bool:
        return (self.belt_x[0] <= point[0] <= self.belt_x[1]
                and self.belt_y[0] <= point[1] <= self.belt_y[1])
