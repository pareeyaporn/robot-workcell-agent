"""Chaos mode: the faults themselves, and what the robot does about each (TASKS.md 3.2)."""

import numpy as np
import pytest

from workcell.bench import INSTRUCTIONS, run_chaos
from workcell.chaos import FAULTS, ChaoticWorkcell
from workcell.layout import BINS, LID_HEIGHT
from workcell.log import EventLog
from workcell.mission import follow
from workcell.offline_planner import OfflinePlanner
from workcell.recording import Recorder, Recording, SceneSettings
from workcell.scene import Workcell
from workcell.skills import Robot
from workcell.tools import Toolbox, run_job


@pytest.fixture
def cell():
    cell = ChaoticWorkcell(3, 3, belt=False, chaos=0.0)
    yield cell
    cell.close()


def positions(robot):
    result = robot.look()
    return {p["id"]: (p["x"], p["y"]) for p in result.details["parts"]}, result.details


def true_position(cell, x, y):
    return min(np.hypot(*(cell.truth_position(n)[:2] - (x, y))) for n in cell.truth_parts)


def test_without_chaos_nothing_changes():
    a, b = Workcell(5, 4), ChaoticWorkcell(5, 4, chaos=0.0)
    results = [run_job(OfflinePlanner(), "put all parts in A", Robot(c)) for c in (a, b)]
    assert results[0] == results[1] and b.faults == []
    np.testing.assert_array_equal(a.data.qpos, b.data.qpos)
    a.close(), b.close()


def test_the_same_seed_gives_the_same_faults():
    runs = []
    for _ in range(2):
        cell = ChaoticWorkcell(5, 4, chaos=0.5)
        run_job(OfflinePlanner(), "put all parts in A", Robot(cell))
        runs.append(cell.faults)
        cell.close()
    assert runs[0] == runs[1] and runs[0]


def test_unknown_faults_are_refused():
    with pytest.raises(ValueError, match="unknown faults"):
        ChaoticWorkcell(1, 1, chaos={"earthquake": 1.0})


def test_waits_for_a_clear_picture(cell):
    robot = Robot(cell)
    for cell._blurred in (True, False):
        cell._unclear_until = cell.time + 2
        found, details = positions(robot)
        assert details["was_unclear"] and cell.time >= cell._unclear_until and len(found) == 3
    assert "was_unclear" not in robot.look().details
    cell._unclear_until = np.inf
    assert robot.look().error == "camera_unclear"


def test_finds_out_that_the_camera_was_bumped(cell):
    robot = Robot(cell)
    before, details = positions(robot)
    assert "camera_moved" not in details
    for _ in range(3):  # also several times
        cell._bumped("")
        cell.run(0.1)
        after, details = positions(robot)
        assert details["camera_moved"] and set(after) == set(before)
        assert all(true_position(cell, *spot) < 0.004 for spot in after.values())
    assert "camera_moved" not in robot.look().details
    assert robot.pick_part("p1").ok


@pytest.mark.parametrize("bin_name", BINS)
def test_does_not_press_against_a_closed_lid(cell, bin_name):
    robot = Robot(cell)
    robot.look()
    assert robot.pick_part("p1").ok
    lid = cell._lid(bin_name)
    lid[2] = 0.076
    result = robot.place(bin_name)
    assert result.error == "bin_blocked" and cell.attached
    lid[2] = -0.35
    assert robot.place(bin_name).ok


def test_waits_until_the_lid_opens_but_not_forever(cell):
    log = EventLog()
    cell._lid("A")[2] = 0.076
    result = run_job(OfflinePlanner(), "put all parts in A", Robot(cell), log)
    assert not result.ok and "the lid of bin A stays closed" in result.summary
    assert not cell.attached  # it put the part back on the table
    assert {cell.truth_bin_of(n) for n in cell.truth_parts} == {None}


def test_feels_it_when_a_part_slips(cell):
    robot = Robot(cell)
    robot.look()
    assert robot.pick_part("p1").ok
    held, dropped_at = cell._attached, cell.time + 0.4
    robot.on_step = lambda: cell.attached and cell.time > dropped_at and cell.suction_off()
    result = robot.place("A")
    assert result.error == "dropped" and cell.time < dropped_at + 1.5  # stops on the way
    robot.on_step = None
    robot.home()
    found, _ = positions(robot)
    assert set(found) == {"p1", "p2", "p3"}  # it knows it again
    assert np.hypot(*(cell.truth_position(held)[:2] - found["p1"])) < 0.005


def test_says_so_when_a_part_falls_into_another_bin(cell):
    robot = Robot(cell)
    robot.look()
    assert robot.pick_part("p1").ok
    x, y = BINS["reject"].center
    near = lambda: np.hypot(*(cell.data.site("cup_tip").xpos[:2] - (x, y))) < 0.02  # noqa: E731
    robot._move_above(x, y)
    robot.on_step = lambda: cell.attached and near() and cell.suction_off()
    result = robot.place("B")
    assert result.error == "wrong_bin" and result.details["fell_into"] == "reject"


def test_a_part_on_the_floor_is_reported_as_lost(cell):
    log = EventLog()
    robot = Robot(cell)
    fell = []
    robot.on_step = lambda: cell.time > 4 and not fell and fell.append(cell._knocked(""))
    result = run_job(OfflinePlanner(), "put all parts in A", robot, log)
    assert fell[0] and result.tally["in_bins"] == {"A": 2}
    assert result.tally["lost"] == 1 and "Lost from view" in result.summary


@pytest.mark.parametrize("kind", FAULTS)
def test_every_kind_of_fault_can_happen_in_a_job(kind):
    log = EventLog()
    _, problems, faults = run_chaos(OfflinePlanner(), INSTRUCTIONS[1], 12, {kind: 1.0}, log)
    assert faults and {f["fault"] for f in faults} == {kind}
    assert all({"mattered", "noticed", "fixed"} <= set(f) for f in faults)
    assert not any(p.startswith("safety") or p.startswith("counted") for p in problems)
    board = follow(log.events)
    assert sum(s.mark == "fault" for s in board.steps) == len(faults)
    times = [s.time for s in board.steps]
    assert times == sorted(times)


def test_the_robot_is_not_told():
    """Faults are in the log for people, and in nothing that a planner gets to see."""
    log = EventLog()
    run_chaos(OfflinePlanner(), INSTRUCTIONS[1], 12, dict.fromkeys(FAULTS, 0.5), log)
    tools = [e for e in log.events if e["kind"] == "tool"]
    assert any(e["kind"] == "fault" for e in log.events)
    assert "fault" not in str([(e["args"], e["result"]) for e in tools])


def test_a_replay_shows_the_lids(tmp_path):
    settings = SceneSettings(seed=3, n_parts=1, belt=False, chaos=0.1)
    cell = settings.build()
    recorder = Recorder(tmp_path, settings)
    recorder.add(cell)
    cell._lid("B")[2] = 0.076
    cell.run(0.5)
    recorder.save(cell)
    recording = Recording(tmp_path)
    again = recording.settings.build()
    for time, height in ((0.0, -0.35), (recording.times[-1], 0.076)):
        again.show(time, recording.at(time), recording.lids_at(time))
        assert again._lid("B")[2] == pytest.approx(height, abs=1e-3)
    cell.close(), again.close()


def test_a_part_that_falls_in_when_the_lid_opens_is_counted():
    cell = ChaoticWorkcell(1, 1, belt=False, chaos=0)
    toolbox = Toolbox(Robot(cell))
    found = toolbox.call("look")["parts"][0]["id"]
    assert toolbox.call("pick", {"part_id": found})["ok"]
    cell._lid("B")[2] = LID_HEIGHT
    assert toolbox.call("place", {"bin": "B"})["error"] == "bin_blocked"
    cell.suction_off()  # it now lies on the lid
    assert toolbox.call("place", {"bin": "B"})["error"] == "dropped"
    assert toolbox.tally()["in_bins"] == {}
    cell._lid("B")[2] = -0.35
    toolbox.call("home")
    assert toolbox.call("look")["fell_in"] == {found: "B"}
    assert toolbox.tally() == {"parts_seen": 1, "in_bins": {"B": 1}}
    assert cell.truth_bin_of("part_0") == "B"


def test_a_belt_part_that_slips_onto_the_table_is_still_a_belt_part():
    """Found in task 57: the part lay on the table, so "leave the table alone" was used for it."""
    cell = ChaoticWorkcell(1, 4, chaos={"slip": 0.0})
    suction_on, dropped = cell.suction_on, []

    def once():
        held = suction_on()
        if held and not dropped:
            dropped.append(cell._attached)
            cell._due.append((cell.time + 2.8, "slip", cell._attached))
        return held

    cell.suction_on = once
    result = run_job(OfflinePlanner(), "leave the table parts, move the belt parts to A",
                     Robot(cell), EventLog())
    assert dropped and cell.faults
    assert {n: cell.truth_bin_of(n) for n in cell.truth_parts} == {
        n: "A" if p.on_belt else None for n, p in cell.truth_parts.items()}, result.summary
