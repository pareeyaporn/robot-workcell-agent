"""The cell's measurements: where things are, and how big they are. Change the cell here.

World frame: the origin is the robot base, z = 0 is the table top, +x points away
from the robot and +y points along the belt's direction of travel. Units are SI.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

Numbers = Sequence[float] | np.ndarray  # a position, a direction or a color

COLORS = {
    "red": (0.85, 0.10, 0.10, 1.0),
    "blue": (0.10, 0.25, 0.85, 1.0),
    "green": (0.10, 0.60, 0.20, 1.0),
}
SHAPES = ("cube", "cylinder")
DEFECTS = ("scratch", "chip", "crack")
DEFECT_RATE = 0.25
# In scenes made with `harder=True`: damage that the simple check was not built for, and marks
# that belong on a good part.
HARD_DEFECTS = ("stain", "dent")
HARMLESS_MARKS = ("label", "dot")

PART_HALF_HEIGHT = 0.02
CUBE_HALF_WIDTH = 0.02
CYLINDER_RADIUS = 0.022
PART_MASS = 0.05
MIN_PART_SPACING = 0.075

# Where table parts are generated: (min, max) of part centers.
PARTS_X = (0.36, 0.52)
PARTS_Y = (-0.20, 0.20)

# Belt: a strip along y whose top sits slightly above the table.
BELT_X = 0.66
BELT_HALF_WIDTH = 0.06
BELT_Y = (-0.62, 0.38)  # ends where the arm can still reach parts that pile up
BELT_TOP = 0.012
BELT_SPAWN_Y = -0.56  # inside the feeder, out of sight of the cameras
FEEDER_Y = (-0.66, -0.48)

# Where a person may reach in: (min, max) in x and y, marked on the table with yellow tape. The
# arm never crosses it, at any height.
OPERATOR_X = (-0.20, 0.42)
OPERATOR_Y = (-0.70, -0.36)

BIN_HALF_WIDTH = 0.085
BIN_WALL_HEIGHT = 0.07
BIN_WALL = 0.004
LID_HEIGHT = BIN_WALL_HEIGHT + 0.006  # the middle of a closed lid

# Yellow dots on the table, from which the overhead camera's place can be measured again.
MARKS = ((0.80, -0.67), (0.80, 0.67), (0.30, 0.67), (-0.20, 0.67), (-0.10, -0.60))
MARK_RADIUS = 0.012

# Arm folded back so that the overhead camera sees the parts, bins and belt.
HOME_QPOS = np.array([0.0, -1.6, 0.0, -2.9, 0.0, 1.6, -0.7853])


@dataclass(frozen=True)
class Bin:
    """A bin: its name, its place and its color."""

    name: str
    label: str
    center: tuple[float, float]
    rgba: tuple[float, float, float, float]


BINS = {
    "A": Bin("A", "A", (0.08, 0.40), COLORS["blue"]),
    "B": Bin("B", "B", (0.27, 0.40), COLORS["green"]),
    "reject": Bin("reject", "REJECT", (0.46, 0.40), COLORS["red"]),
}
