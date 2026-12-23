"""Checking a finished job against the simulator, for the dashboard (TASKS.md 4.2)."""

import inspect

import pytest

from workcell import ai_planner, offline_planner, skills, tools
from workcell.accuracy import GOALS, check_job
from workcell.demos import DEMOS
from workcell.inspection import Verdict, check_close_up
from workcell.live import LiveCell
from workcell.log import EventLog
from workcell.mission import follow
from workcell.offline_planner import OfflinePlanner
from workcell.recording import SceneSettings
from workcell.run_benchmark import Truth
from workcell.scene import Workcell
from workcell.skills import Robot
from workcell.tools import run_job


def run(text, inspector=check_close_up):
    cell = Workcell(3, 4, belt=False)
    robot = Robot(cell, inspector=inspector)
    truth = Truth(cell, robot)
    result = run_job(OfflinePlanner(), text, robot, EventLog(on_event=truth))
    return cell, truth, result


def test_a_right_job_and_a_wrong_report():
    text = "put all parts in A"
    cell, truth, result = run(text)
    found = check_job(cell, truth, result.tally, text)
    assert (found["in_bins"], found["in_bins_right"], found["accuracy"]) == (4, 4, 1.0)
    assert found["problems"] == []
    wrong = check_job(cell, truth, {"in_bins": {"A": 3, "B": 1}}, text)
    assert (wrong["in_bins_right"], wrong["accuracy"]) == (3, 0.75)
    assert check_job(cell, truth, result.tally, "my own words")["problems"] is None
    assert check_job(cell, truth, result.tally, text, changed=True)["problems"] is None


def test_notices_a_wrong_judgment_of_damage():
    text = "good parts to A, damaged parts to reject"
    cell, truth, result = run(text, lambda image: Verdict(False, "none", 0.9, "it looks good"))
    damaged = sum(bool(p.defect) for p in cell.truth_parts.values())
    found = check_job(cell, truth, result.tally, text)
    assert damaged and found["judged_right"] == 4 - damaged and found["accuracy"] < 1
    assert len(found["problems"]) == damaged  # they went to A


@pytest.mark.parametrize("demo", [d for d in DEMOS if d.text and not d.ai], ids=lambda d: d.id)
def test_the_demos_have_a_goal_unless_nothing_should_move(demo):
    assert bool(demo.goal) != (demo.id in ("unsafe", "unclear_request"))


def test_the_robot_never_gets_the_answer():
    for module in (skills, tools, offline_planner, ai_planner):
        assert "accuracy" not in inspect.getsource(module)
    assert len(GOALS) > 100


def test_the_dashboard_gets_it_when_the_job_is_over():
    from tests.test_live import wait_for
    live = LiveCell(SceneSettings(seed=3, n_parts=2, belt=False), height=180)
    try:
        live.speed = 8.0
        live.instruct("put all parts in A")
        board = follow(wait_for(live, lambda s: follow(s.events).check, timeout=180).events)
        assert board.state == "done" and board.check["accuracy"] == 1.0
        assert board.check["problems"] == []
    finally:
        live.stop()
