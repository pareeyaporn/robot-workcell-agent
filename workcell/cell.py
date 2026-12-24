"""What the robot's code needs from the cell it works in, simulated or real.

The skills use nothing else, so they do not depend on the simulator. `Workcell` (scene.py) is
the simulated cell. To use a real arm, write another class with these members, and keep the
arm's own certified safety system: the safety shield here does not replace it.
"""

from __future__ import annotations

from typing import Protocol

import mujoco
import numpy as np


class Cell(Protocol):
    """Everything the skills and planners may use of the cell, simulated or real."""

    belt_speed: float  # m/s; 0 without a belt
    model: mujoco.MjModel  # describes the arm, for kinematics. A new one means a new scene

    # --- time

    @property
    def time(self) -> float:
        """Seconds since the start."""

    @property
    def control_period(self) -> float:
        """Seconds between control updates."""

    def tick(self) -> None:
        """Let one control period pass."""

    # --- arm

    def joint_positions(self) -> np.ndarray:
        """The arm's joint angles now, in radians."""

    def command_joints(self, target: np.ndarray) -> None:
        """Set the joint angles that the arm steers to. Only `Robot._follow` may cause this,
        after the safety shield has approved the motion."""

    # --- suction cup and bins

    @property
    def attached(self) -> bool:
        """Whether the cup holds a part, by its vacuum sensor."""

    def suction_on(self) -> bool:
        """Turn suction on. Returns whether a part is held."""

    def suction_off(self) -> None: ...

    def bin_count(self, bin_name: str) -> int:
        """How many parts are in a bin, by its counter."""

    # --- cameras

    def render(self, camera: str, width: int, height: int) -> np.ndarray:
        """An RGB image from the "overhead" or "wrist" camera."""

    def camera_calibration(self, camera: str) -> tuple[np.ndarray, np.ndarray, float]:
        """Position, rotation matrix and vertical field of view (radians) of a camera."""
