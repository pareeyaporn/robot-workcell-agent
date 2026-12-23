"""Picking parts from the moving belt. True positions are used here, in tests, only."""

from dataclasses import replace

import numpy as np
import pytest

from workcell.kinematics import BeltCatch, Kinematics
from workcell.layout import BELT_TOP, BELT_X, BINS
from workcell.safety import Shield
from workcell.scene import Workcell
from workcell.skills import CATCH_Y, Robot, _Failed
from workcell.tools import Toolbox

IN_VIEW = -0.45  # parts are out of the feeder from here


def speed_of(cell, name):
    return cell.data.joint(f"{name}_free").qvel[1]


def wait_until(cell, condition, timeout=60):
    end = cell.time + timeout
    while not condition():
        assert cell.time < end, "timed out"
        cell.step(5)


def belt_parts(cell):
    return [n for n, p in cell.truth_parts.items() if p.on_belt]


def test_catches_moving_parts_over_50_seeds():
    """TASKS.md 1.4: 80%+ of belt parts, at random belt speeds and starting points."""
    caught = 0
    for seed in range(50):
        rng = np.random.default_rng(1000 + seed)
        speed, first_seen = rng.uniform(0.03, 0.12), rng.uniform(-0.44, -0.20)
        cell = Workcell(seed, 2, belt_speed=speed)
        (name,) = belt_parts(cell)
        wait_until(cell, lambda: cell.truth_position(name)[1] >= first_seen)
        robot = Robot(cell)
        x, y, _ = cell.truth_position(name)
        result = robot.pick(x, y, speed=speed)
        assert result.ok or result.error == "too_late"  # never grabs at nothing
        if result.ok:
            target = str(rng.choice(list(BINS)))
            result = robot.place(target)
            assert result.ok == (cell.truth_bin_of(name) == target)
        caught += result.ok
    print(f"\nMoving parts caught and placed: {caught} of 50")
    assert caught / 50 >= 0.80


@pytest.mark.parametrize("seed, interval", [(0, 15.0), (1, 15.0), (2, 4.0), (3, 4.0)])
def test_clears_the_whole_belt(seed, interval):
    """At the normal pace every part is caught on the move. When parts come faster than the
    arm can work, the missed ones are picked up at the end of the belt."""
    cell = Workcell(seed, 8, spawn_interval=interval)
    arm = {i for i in range(cell.model.nbody)
           if cell.model.body(i).name.startswith("link") or cell.model.body(i).name == "attachment"}
    cup = cell.model.body("suction_cup").id
    parts = {cell.model.body(n).id for n in cell.truth_parts}
    problems = set()

    def watch():
        for contact in cell.data.contact[: cell.data.ncon]:
            a, b = (int(i) for i in cell.model.geom_bodyid[contact.geom])
            if {a, b} & arm or (cup in (a, b) and not {a, b} & parts):
                problems.add((cell.model.body(a).name, cell.model.body(b).name))

    robot = Robot(cell, on_step=watch)
    for name in belt_parts(cell):
        wait_until(cell, lambda: cell.truth_position(name)[1] > IN_VIEW)
        x, y, _ = cell.truth_position(name)
        result = robot.pick(x, y, speed=cell.belt_speed)
        if not result.ok:
            assert result.error == "too_late" and interval < 15
            wait_until(cell, lambda: abs(speed_of(cell, name)) < 0.003)
            x, y, _ = cell.truth_position(name)
            assert robot.pick(x, y).ok
        assert robot.place("A").ok
        assert cell.truth_bin_of(name) == "A"
    assert not problems


def test_uses_the_time_a_part_was_seen():
    cell = Workcell(3, 2)
    (name,) = belt_parts(cell)
    wait_until(cell, lambda: cell.truth_position(name)[1] > IN_VIEW)
    (x, y, _), seen_at = cell.truth_position(name), cell.time
    cell.run(1.5)  # the part has moved on since it was seen
    assert Robot(cell).pick(x, y, speed=cell.belt_speed, seen_at=seen_at).ok


def test_belt_pick_errors():
    robot = Robot(Workcell(3, 2))
    assert robot.pick(0.45, 0.0, speed=0.05).error == "not_on_belt"
    assert robot.pick(BELT_X, 0.30, speed=0.05).error == "too_late"
    assert robot.pick(BELT_X, -0.4, speed=-0.05).error == "unreachable"
    assert robot.pick(BELT_X, -0.4, speed=0.05, seen_at=float("nan")).error == "unreachable"
    assert robot.pick(BELT_X, -0.4, speed=0.05, seen_at=robot.cell.time).error == "nothing_there"


def test_catch_matches_the_belt_at_contact():
    catch = BeltCatch(BELT_X, 0.0, 0.08, contact_z=0.05, hover_z=0.16, lift_z=0.22)
    before, at, after = catch.tip(catch.DESCENT + np.array([-0.05, 0.0, 0.05]))
    np.testing.assert_allclose(at, [BELT_X, 0.0, 0.05], atol=1e-9)
    assert (after - before)[1] / 0.1 == pytest.approx(0.08)
    ends = catch.tip(np.array([0, 0.01, catch.duration - 0.01, catch.duration]))[:, 1]
    assert abs(ends[1] - ends[0]) < 1e-5 and abs(ends[3] - ends[2]) < 1e-5  # at rest


def test_shield_allows_low_motion_only_along_the_belt():
    kin = Kinematics(Workcell(0, 2).model)

    def check(x):
        catch = BeltCatch(x, 0.0, 0.08, contact_z=0.05, hover_z=0.16, lift_z=0.22)
        motion = catch.trajectory(kin, kin.inverse(catch.hover).qpos)
        return Shield().check(motion, kin, motion.qpos(0), load_height=0.04)

    assert check(BELT_X) is None
    assert "sideways" in check(0.45)
    assert CATCH_Y[0] > Shield().belt_y[0] and CATCH_Y[1] < Shield().belt_y[1]


def test_looks_before_catching_a_part_on_the_belt():
    """It does not touch a part of another color, or an empty belt, where its part should be."""
    robot = Robot(Workcell(3, 2))
    while not (seen := [p for p in robot.look().details["parts"] if p["speed"]]):
        robot.wait(1.0)
    part = robot._tracker.parts[seen[0]["id"]]
    wrong = "red" if part.color != "red" else "blue"
    robot._tracker.parts[part.id] = replace(part, color=wrong)
    heights = []
    robot.on_step = lambda: heights.append(robot.cell.data.site("cup_tip").xpos[2])
    result = robot.pick_part(part.id)
    assert (result.error, robot.cell.attached) == ("nothing_there", False)
    assert min(heights) > BELT_TOP + 0.04 + 0.01  # it turned back above the part


def at_the_end(seed=1):
    """A robot that has seen a part resting at the end of the belt."""
    robot = Robot(Workcell(seed, 2, spawn_interval=60))
    robot.wait(20)
    robot.look()
    (part,) = (p for p in robot._tracker.parts.values() if p.on_belt and not p.speed)
    return robot, part


def test_a_part_that_comes_down_the_belt_is_expected_behind_the_one_in_its_way():
    robot, part = at_the_end()
    robot._tracker.parts["next"] = replace(part, id="next", x=part.x + 0.02, y=part.y - 0.2,
                                           speed=0.05, seen_at=robot.cell.time)
    robot._tracker.parts["beside"] = replace(robot._tracker.parts["next"], id="beside",
                                             x=part.x - 0.045)
    later = {round(x - part.x, 3): y for x, y, _ in robot._loose(30.0)}
    assert later[0.02] == pytest.approx(part.y - 0.04)
    assert later[-0.045] == pytest.approx(part.y, abs=0.005)


def test_a_part_is_lifted_even_if_another_seems_to_be_in_the_same_place(monkeypatch):
    """The robot used to stop with the part in its cup, and did not know that it held it."""
    robot, part = at_the_end()
    touch = robot.cell.suction_on

    def touch_and_guess():
        held = touch()
        if held:
            robot._tracker.parts["ghost"] = replace(part, id="ghost", x=part.x + 0.031)
        return held

    monkeypatch.setattr(robot.cell, "suction_on", touch_and_guess)
    assert robot.pick_part(part.id).ok
    assert robot.place("A").ok
    assert robot.cell.bin_count("A") == 1


def test_a_part_that_cannot_be_lifted_yet_is_still_known_to_be_held(monkeypatch):
    robot, part = at_the_end()
    toolbox = Toolbox(robot)
    toolbox.call("look")
    rise = robot._rise

    def blocked():
        if robot.cell.attached:
            raise _Failed("part_in_the_way", message="look again")
        rise()

    monkeypatch.setattr(robot, "_rise", blocked)
    result = toolbox.call("pick", {"part_id": part.id})
    assert not result["ok"] and result["in_the_cup"]
    assert [p.id for p in toolbox.with_status("held")] == [part.id]
    monkeypatch.undo()
    assert toolbox.call("place", {"bin": "B"})["ok"]
    assert toolbox.parts[part.id].status == "done"


@pytest.mark.parametrize("seed", [45101, 45300])
def test_the_side_of_a_cylinder_does_not_make_it_a_cube(seed):
    """Parts that crowd at the end of the belt. The outline alone was misread in these scenes."""
    cell = Workcell(seed, 8, spawn_interval=8, varied=True)
    robot = Robot(cell)
    robot.wait(44)
    robot.look()
    for part in [p for p in robot._tracker.parts.values() if p.on_belt]:
        truth = min(cell.truth_parts.values(), key=lambda p: np.hypot(
            *(cell.truth_position(p.name)[:2] - (part.x, part.y))))
        misread = robot.pick_part(part.id).error == "other_shape"
        assert not (misread and truth.shape == part.shape)
        if cell.attached:
            robot.place("AB"[seed % 2])
