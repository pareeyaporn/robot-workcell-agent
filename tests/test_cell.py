"""The robot's code depends on the `Cell` interface, not on the simulator."""

import pytest

from workcell.cell import Cell
from workcell.offline_planner import OfflinePlanner
from workcell.scene import Workcell
from workcell.skills import Robot
from workcell.tools import run_job

MEMBERS = {n for n in {**vars(Cell), **Cell.__annotations__} if not n.startswith("_")}


class OnlyTheInterface:
    """Passes on what `Cell` promises, and nothing else, as a real cell would."""

    def __init__(self, cell):
        self._cell = cell

    def __getattr__(self, name):
        if name not in MEMBERS:
            raise AttributeError(f"{name} is not part of Cell")
        return getattr(self._cell, name)


def test_a_whole_job_needs_only_the_interface():
    simulated = Workcell(5, 3, belt=False, varied=True)
    cell = OnlyTheInterface(simulated)
    with pytest.raises(AttributeError):
        _ = cell.data
    result = run_job(OfflinePlanner(), "good parts to A, damaged parts to reject", Robot(cell))
    assert result.ok
    for name, part in simulated.truth_parts.items():
        assert simulated.truth_bin_of(name) == ("reject" if part.defect else "A")
