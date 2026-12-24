"""Scripted jobs that are told where the parts are. No AI and no vision.

They read true part
positions from the simulator, so they are for demos and the dashboard's manual controls
only. The agent must never use this module.
"""

from __future__ import annotations

from dataclasses import dataclass

from workcell.layout import BELT_SPAWN_Y, FEEDER_Y
from workcell.scene import Workcell
from workcell.skills import Robot, SkillResult

OUT_OF_FEEDER = FEEDER_Y[1] + 0.03


@dataclass(frozen=True)
class Delivery:
    """How moving one part to a bin went."""

    part: str
    bin: str
    result: SkillResult
    picked_from: str  # "table", "moving belt" or "end of belt"

    @property
    def summary(self) -> str:
        if self.result.ok:
            return f"{self.part}: picked from the {self.picked_from}, placed in {self.bin}"
        message = self.result.details.get("message", "")
        return f"{self.part}: failed, {self.result.error}" + (f" ({message})" if message else "")


def deliver(robot: Robot, part: str, bin_name: str) -> Delivery:
    """Bring one part to a bin, waiting for it first if it is still in the feeder."""
    cell = robot.cell
    assert isinstance(cell, Workcell)  # only the simulator knows true positions
    source = "table"
    speed = 0.0
    if cell.truth_parts[part].on_belt and cell.truth_bin_of(part) is None:
        while cell.truth_position(part)[2] < 0 or cell.truth_position(part)[1] < OUT_OF_FEEDER:
            robot.wait(0.05)
        speed = cell.belt_speed if _is_moving(cell, part) else 0.0
        source = "moving belt" if speed else "end of belt"
    x, y, _ = cell.truth_position(part)
    result = robot.pick(x, y, speed=speed)
    if result.error == "too_late":
        while _is_moving(cell, part):
            robot.wait(0.1)
        source = "end of belt"
        x, y, _ = cell.truth_position(part)
        result = robot.pick(x, y)
    if result.ok:
        result = robot.place(bin_name)
    return Delivery(part, bin_name, result, source)


def visible_from(cell: Workcell, part: str) -> float:
    """The time at which a belt part comes out of the feeder."""
    return cell.truth_parts[part].spawn_time + (OUT_OF_FEEDER - BELT_SPAWN_Y) / cell.belt_speed


def _is_moving(cell: Workcell, part: str) -> bool:
    return abs(cell.data.joint(f"{part}_free").qvel[1]) > 0.003
