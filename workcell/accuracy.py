"""Checks a finished job against the simulator, for people to see (TASKS.md 4.2).

The robot only knows what its cameras saw, so it cannot know whether it was right. This compares
what it reported with what is true. It runs after the job has ended, and only the dashboard gets
the answer: nothing here reaches a planner, an inspector or the robot.
"""

from __future__ import annotations

import re
from collections import Counter

from workcell import wording
from workcell.benchmark import TASKS, WITHOUT_RULES, Task, misplaced
from workcell.demos import DEMOS
from workcell.run_benchmark import Truth
from workcell.scene import Workcell


def _plain(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


# Instructions whose right result was written down. Whether another one was understood as it was
# meant is for people to judge.
GOALS = {_plain(text): goal for text, goal in [
    *((t.text, t.goal) for t in [*TASKS, *wording.TASKS]),
    *((d.text, d.goal) for d in DEMOS if d.text and d.goal)] if goal not in WITHOUT_RULES}


def check_job(cell: Workcell, truth: Truth, tally: dict, instruction: str,
              changed: bool = False) -> dict:
    """How many parts are in the bins that the robot reported, how often it judged damage right,
    and, for an instruction with a known goal, what is not where it should be."""
    gone = {f["part"] for f in getattr(cell, "faults", []) if f["fault"] == "knocked"}
    parts = {name: part for name, part in cell.truth_parts.items() if name not in gone}
    bins = {name: cell.truth_bin_of(name) for name in parts}
    real = Counter(b for b in bins.values() if b)
    said = Counter(tally.get("in_bins", {}))
    judged = [bool(cell.truth_parts[name].defect) == damaged
              for name, damaged in truth.inspected.items()]
    goal = None if changed else GOALS.get(_plain(instruction))
    checked = max(real.total(), said.total()) + len(judged)
    right = (real & said).total() + sum(judged)
    return {
        "in_bins": max(real.total(), said.total()), "in_bins_right": (real & said).total(),
        "judged": len(judged), "judged_right": sum(judged),
        "accuracy": round(right / checked, 3) if checked else None,
        "problems": None if goal is None else misplaced(
            Task(0, 1, instruction, goal, 0), parts, bins)}
