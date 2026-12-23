"""Skills on parts that are not moving. True positions are used here, in tests, only."""

from dataclasses import replace

import numpy as np
import pytest

from workcell.kinematics import MAX_JOINT_ACCELERATION, MAX_JOINT_SPEED
from workcell.layout import BIN_HALF_WIDTH, BIN_WALL_HEIGHT, BINS, HOME_QPOS
from workcell.offline_planner import OfflinePlanner
from workcell.scene import Workcell
from workcell.scripted import deliver
from workcell.skills import Robot, Stopped
from workcell.tools import run_job


class RefuseEverything:
    def check(self, *args, **kwargs):
        return "refused for this test"


def pick_part(robot, name):
    x, y, _ = robot.cell.truth_position(name)
    return robot.pick(x, y)


def test_pick_and_place_over_50_seeds():
    """TASKS.md 1.4: 95%+ on 50 random seeds, checked against the true state."""
    tried = succeeded = 0
    for seed in range(50):
        robot = Robot(Workcell(seed, 2, belt=False))
        rng = np.random.default_rng(seed)
        for name in robot.cell.truth_parts:
            target = str(rng.choice(list(BINS)))
            result = pick_part(robot, name)
            if result.ok:
                result = robot.place(target)
            landed = robot.cell.truth_bin_of(name) == target
            assert result.ok == landed  # skills never misreport the outcome
            tried += 1
            succeeded += landed
    print(f"\nStill parts picked and placed: {succeeded} of {tried}")
    assert tried == 100
    assert succeeded / tried >= 0.95


def test_only_the_cup_touches_anything():
    """Clearing a full table disturbs no other part, and hits no bin, table or belt."""
    cell = Workcell(3, 8, belt=False)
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
    waiting = {n: cell.truth_position(n) for n in cell.truth_parts}
    for i, name in enumerate(list(waiting)):
        assert pick_part(robot, name).ok
        del waiting[name]
        assert robot.place(list(BINS)[i % 3]).ok
        for other, start in waiting.items():
            assert np.linalg.norm(cell.truth_position(other) - start) < 0.002
    assert not problems


@pytest.mark.parametrize("belt", [False, True])
def test_measured_motion_is_gentle(belt):
    """The arm's real motion, not only the plan, stays within the Panda's limits."""
    cell = Workcell(3, 4 if not belt else 2, belt=belt)
    speeds, torques = [], []

    def record():
        speeds.append(cell.data.qvel[:7].copy())
        torques.append(cell.data.actuator_force[:7].copy())

    robot = Robot(cell, on_step=record)
    for name in cell.truth_parts:
        assert deliver(robot, name, "A").result.ok
    dt = cell.control_period
    acceleration = np.abs(np.diff(speeds, axis=0)) / dt
    assert (acceleration.max(axis=0) < MAX_JOINT_ACCELERATION).all()
    assert (np.abs(torques).max(axis=0) < 0.5 * cell.model.actuator_forcerange[:7, 1]).all()
    assert (np.abs(speeds).max(axis=0) < 0.6 * MAX_JOINT_SPEED).all()


def test_one_bin_holds_eight_parts():
    robot = Robot(Workcell(5, 8, belt=False))
    for name in robot.cell.truth_parts:
        assert pick_part(robot, name).ok
        assert robot.place("A").ok
    assert robot.cell.bin_count("A") == 8


def test_home_returns_to_the_start():
    robot = Robot(Workcell(1, 1, belt=False))
    assert pick_part(robot, "part_0").ok
    assert robot.place("B").ok
    assert robot.home().ok
    np.testing.assert_allclose(robot.cell.data.qpos[:7], HOME_QPOS, atol=0.01)


def test_errors_say_what_went_wrong():
    robot = Robot(Workcell(1, 1, belt=False))
    assert robot.place("A").error == "not_holding"
    assert robot.pick(0.30, -0.22).error == "nothing_there"
    assert robot.pick(1.5, 0.0).error == "unreachable"
    assert robot.pick(float("nan"), 0.0).error == "unreachable"
    assert pick_part(robot, "part_0").ok
    assert robot.pick(0.4, 0.0).error == "already_holding"
    assert robot.place("C").error == "unknown_bin"
    assert robot.place("reject").ok


@pytest.mark.parametrize("seconds", np.arange(0.2, 2.4, 0.3))
@pytest.mark.parametrize("bin_name", ["A", "B", "reject"])
def test_a_part_that_comes_off_never_lands_in_another_bin(bin_name, seconds):
    robot = Robot(Workcell(1, 1, belt=False))
    assert pick_part(robot, "part_0").ok
    dropped_at = robot.cell.time + seconds

    def lose_it():
        if robot.cell.time > dropped_at:
            robot.cell.suction_off()

    robot.on_step = lose_it
    result = robot.place(bin_name)
    fell_into = robot.cell.truth_bin_of("part_0")
    assert fell_into in (None, bin_name)
    assert result.ok == (fell_into == bin_name)  # and it says so truthfully
    assert result.ok or result.error == "dropped"


def test_falling_into_another_bin_is_reported():
    robot = Robot(Workcell(1, 1, belt=False))
    assert pick_part(robot, "part_0").ok
    robot._carry_above = robot_over_b(robot)
    result = robot.place("A")
    assert (result.error, result.details["fell_into"]) == ("wrong_bin", "B")


def robot_over_b(robot):
    """Something goes wrong with the route, and the part comes off over bin B."""
    def carry(x, y, bin_name, until):
        robot._move_above(*BINS["B"].center)
        robot.cell.suction_off()
    return carry


def test_nothing_moves_when_the_shield_refuses():
    robot = Robot(Workcell(1, 1, belt=False), shield=RefuseEverything())
    before = robot.cell.data.qpos[:7].copy()
    for result in (robot.home(), pick_part(robot, "part_0")):
        assert result.error == "unsafe"
    np.testing.assert_array_equal(robot.cell.data.qpos[:7], before)


def test_robot_follows_a_scene_reset():
    robot = Robot(Workcell(1, 1, belt=False))
    robot.cell.reset(2, 3, belt=False)
    assert pick_part(robot, "part_2").ok and robot.place("A").ok


@pytest.mark.parametrize("moment", [0.3, 2.0, 3.7, 5.4, 7.1, 14.0, 22.5, 28.0, 33.1])
def test_stops_at_any_moment_and_can_go_on(moment):
    """While looking, inspecting, picking, carrying and placing."""
    cell = Workcell(3, 8, varied=True)
    robot = Robot(cell, should_stop=lambda: cell.time >= moment)
    with pytest.raises(Stopped):
        run_job(OfflinePlanner(), "good blue parts to B, damaged to reject", robot)
    assert cell.time - moment < 0.2  # as fast as the real arm may brake
    held, stopped_at = cell.attached, cell.joint_positions()
    cell.run(0.5)
    assert np.abs(cell.joint_positions() - stopped_at).max() < 0.01  # radians
    assert cell.attached == held
    robot.should_stop = lambda: False
    assert (robot.place("A") if held else robot.home()).ok
    cell.close()


@pytest.mark.parametrize("seed", range(4))
def test_knows_a_cube_from_a_cylinder_just_before_touching_it(seed):
    """A neighbor of the same color, but another shape, is not picked by mistake."""
    robot = Robot(Workcell(seed, 4, belt=False, varied=True))
    for found in robot.look().details["parts"]:
        part = robot._tracker.parts[found["id"]]
        other = "cylinder" if part.shape == "cube" else "cube"
        robot._tracker.parts[part.id] = replace(part, shape=other)
        result = robot.pick_part(part.id)
        assert (result.error, robot.cell.attached) == ("other_shape", False)
        now = next(p for p in robot.look().details["parts"] if p["id"] == part.id)
        assert now["shape"] == part.shape and now["refound"]  # it believes the closer look
        assert robot.pick_part(part.id).ok
        assert robot.place("A").ok


def test_a_part_that_falls_while_waiting_over_its_bin_is_counted():
    robot = Robot(Workcell(1, 1, belt=False))
    found = robot.look().details["parts"][0]["id"]
    assert robot.pick_part(found).ok
    robot._move_above(*BINS["B"].center)
    robot.cell.suction_off()
    result = robot.place("B")
    assert result.ok and result.details["came_off"]
    assert robot.cell.truth_bin_of("part_0") == "B"
    assert robot.place("B").error == "not_holding"


def put(cell, name, x, y, z):
    joint = cell.data.joint(f"{name}_free")
    joint.qpos[:3], joint.qpos[3:], joint.qvel[:] = (x, y, z), (1, 0, 0, 0), 0


@pytest.mark.parametrize("seed", [1, 2, 3, 5])  # the same and different colors and shapes
@pytest.mark.parametrize("place", [(0.42, 0.0), (0.50, -0.17), (0.52, 0.27)])
def test_picks_up_a_part_that_lies_on_another(seed, place):
    cell = Workcell(seed, 2, belt=False, varied=True)
    robot = Robot(cell)
    put(cell, "part_0", *place, 0.02)
    put(cell, "part_1", place[0] + 0.004, place[1] - 0.003, 0.061)
    cell.run(0.5)
    assert cell.truth_position("part_1")[2] > 0.05
    for _ in range(4):  # a shape can be misread at first
        parts = robot.look().details["parts"]
        if not parts:
            break
        if robot.pick_part(parts[0]["id"]).ok:
            assert robot.place("A").ok
        robot.home()
    assert cell.bin_count("A") == 2


@pytest.mark.parametrize(("bin_name", "side"), [
    ("A", (0.0, -1)), ("B", (0.5, -1)), ("reject", (-1, 0))])
@pytest.mark.parametrize("seed", [2, 3])
def test_picks_up_a_dropped_part_that_stands_on_the_wall_of_a_bin(seed, bin_name, side):
    cell = Workcell(seed, 2, belt=False, varied=True)
    robot = Robot(cell)
    part = robot.look().details["parts"][0]["id"]
    assert robot.pick_part(part).ok
    held, robot._held = robot._held, None
    name = cell._attached
    center = BINS[bin_name].center
    robot._move_above(*center)
    cell.suction_off()
    robot._lose_held(held)
    x, y = np.array(center) + np.array(side) * (BIN_HALF_WIDTH - 0.002)  # in balance
    put(cell, name, x, y, BIN_WALL_HEIGHT + 0.0202)
    robot.home()
    assert cell.truth_position(name)[2] > 0.08 and cell.truth_bin_of(name) is None
    seen = {p["id"]: p for p in robot.look().details["parts"]}
    assert "wall" in seen[part]["note"]
    assert np.hypot(seen[part]["x"] - x, seen[part]["y"] - y) < 0.01
    assert robot.pick_part(part).ok
    assert robot.place("B").ok and cell.truth_bin_of(name) == "B"


def part_near_the_base(x, y, seed=3, **robot_options):
    cell = Workcell(seed, 2, belt=False, varied=True)
    name = list(cell.truth_parts)[0]
    put(cell, name, x, y, 0.0202)
    robot = Robot(cell, **robot_options)
    part = min(robot.look().details["parts"], key=lambda p: np.hypot(p["x"] - x, p["y"] - y))
    return cell, robot, name, part["id"]


@pytest.mark.parametrize(("x", "y"), [
    (0.071, 0.277), (0.136, 0.225), (0.122, 0.257), (0.14, 0.26), (0.20, 0.18), (0.27, -0.10)])
def test_reaches_parts_near_its_own_base(x, y):
    """Dropped parts ended up at the first four spots, and the usual posture does not get there."""
    cell, robot, name, part = part_near_the_base(x, y)
    verdict = robot.inspect(part)
    assert verdict.ok, verdict
    assert verdict.details["defect"] == (cell.truth_parts[name].defect is not None)
    robot.look()
    assert robot.pick_part(part).ok
    assert robot.place("B").ok and cell.truth_bin_of(name) == "B"


def test_can_stop_and_go_on_near_its_own_base():
    cell, robot, name, part = part_near_the_base(0.136, 0.225)
    for wait in (0.6, 1.5, 2.5, 3.5):
        moment = cell.time + wait
        robot.should_stop = lambda: cell.time >= moment
        with pytest.raises(Stopped):
            robot.pick_part(part)
        robot.should_stop = lambda: False
        assert robot.home().ok
        robot.look()
        if cell.attached:
            break
    assert cell.attached or robot.pick_part(part).ok
    assert robot.place("A").ok and cell.truth_bin_of(name) == "A"


def test_says_so_when_a_part_is_too_close_to_its_base():
    _, robot, _, part = part_near_the_base(0.16, 0.10)
    assert robot.pick_part(part).error == "unreachable"
    assert robot.home().ok
