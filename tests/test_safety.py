import numpy as np
import pytest

from workcell.kinematics import MAX_JOINT_ACCELERATION, Kinematics, Trajectory
from workcell.layout import BIN_HALF_WIDTH, BIN_WALL_HEIGHT, BINS, HOME_QPOS
from workcell.log import EventLog
from workcell.mission import follow
from workcell.offline_planner import OfflinePlanner
from workcell.safety import Shield
from workcell.scene import Workcell
from workcell.skills import Robot, Stopped
from workcell.tools import run_job

HIGH = Shield(link_clearance=-1, table_clearance=-1, travel_clearance=-1)  # only the newer rules


@pytest.fixture(scope="module")
def kin():
    return Kinematics(Workcell(0, 0, belt=False).model)


def check(kin, start, end, load=0.0, shield=Shield()):
    a, b = kin.inverse(start), kin.inverse(end)
    assert a.ok and b.ok
    return shield.check(Trajectory([a.qpos, b.qpos]), kin, a.qpos, load)


def test_normal_moves_are_allowed(kin):
    assert check(kin, (0.4, -0.1, 0.22), (0.27, 0.4, 0.22), load=0.04) is None
    assert check(kin, (0.4, -0.1, 0.10), (0.4, -0.1, 0.03)) is None


def test_lifting_a_part_off_the_table_is_allowed(kin):
    assert check(kin, (0.4, 0, 0.04), (0.4, 0, 0.10), load=0.04) is None


@pytest.mark.parametrize(
    "start, end, load, reason",
    [
        ((0.4, 0, 0.10), (0.4, 0, -0.02), 0.0, "hit the table"),
        ((0.4, 0, 0.10), (0.4, 0, 0.02), 0.04, "hit the table"),
        ((0.4, -0.1, 0.05), (0.4, 0.1, 0.05), 0.0, "sideways"),
        ((0.4, -0.1, 0.12), (0.4, 0.1, 0.12), 0.04, "sideways"),  # the held part is low
        ((0.4, 0.4, 0.22), (0.4, 0.6, 0.22), 0.0, "workspace"),
    ],
)
def test_unsafe_moves_are_refused(kin, start, end, load, reason):
    assert reason in check(kin, start, end, load)


def test_too_fast_is_refused(kin):
    motion = Trajectory([HOME_QPOS, kin.inverse((0.5, 0.2, 0.22)).qpos])
    motion.duration *= 0.7
    assert "too fast" in Shield().check(motion, kin, HOME_QPOS)


def test_joint_limits_and_bad_numbers_are_refused(kin):
    beyond = HOME_QPOS.copy()
    beyond[6] = 3.0  # only spins the cup, so no other rule applies
    assert "limit" in Shield().check(Trajectory([HOME_QPOS, beyond]), kin, HOME_QPOS)
    broken = Trajectory([HOME_QPOS, HOME_QPOS])
    broken.waypoints[1, 0] = np.nan
    assert "not a valid" in Shield().check(broken, kin, HOME_QPOS)


def test_must_start_where_the_arm_is(kin):
    goal = kin.inverse((0.5, 0.2, 0.22)).qpos
    assert "start" in Shield().check(Trajectory([goal, goal]), kin, HOME_QPOS)


def test_too_hard_is_refused(kin):
    motion = Trajectory([kin.inverse((0.5, 0.2, 0.22)).qpos, kin.inverse((0.5, 0.18, 0.22)).qpos])
    motion.duration *= 0.8  # a short move: its speed is still fine
    assert "too hard" in Shield().check(motion, kin, motion.waypoints[0])


def test_the_operator_area_is_never_crossed(kin):
    into = check(kin, (0.4, -0.1, 0.22), (0.35, -0.42, 0.22))
    assert "operator area" in into
    high = check(kin, (0.4, -0.1, 0.40), (0.35, -0.42, 0.40))  # at any height
    assert "operator area" in high


def test_collisions_are_predicted(kin):
    folded = HOME_QPOS.copy()
    folded[1], folded[3], folded[5] = -1.7, -3.0, 0.1
    assert kin.touches(HOME_QPOS) is None
    assert kin.touches(folded) == "itself"
    wall = np.array(BINS["A"].center) + [0.081, 0]
    assert "hit bin A" in check(kin, (*wall, 0.22), (*wall, 0.05), shield=HIGH)
    low = Shield(z=(-1, 1), link_clearance=-1, table_clearance=-1, travel_clearance=-1)
    assert "hit the table" in check(kin, (0.4, 0, 0.1), (0.4, 0, -0.005), shield=low)


def test_a_held_part_must_fit_into_the_bin(kin):
    x, y = BINS["B"].center
    assert check(kin, (x + 0.035, y, 0.22), (x + 0.035, y, 0.07), load=0.04) is None
    assert "wall of bin B" in check(kin, (x + 0.07, y, 0.22), (x + 0.07, y, 0.07), load=0.04)


def test_an_early_stop_brakes_no_harder_than_the_arm_may():
    cell = Workcell(0, 0, belt=False)
    speeds = []
    robot = Robot(cell, should_stop=lambda: cell.time > 0.9)
    command = cell.command_joints
    cell.command_joints = lambda q: (speeds.append(q.copy()), command(q))
    with pytest.raises(Stopped):
        robot._move_above(0.45, 0.3)
    moves = np.diff(np.array(speeds), axis=0) / cell.control_period
    braking = np.abs(np.diff(moves[-8:], axis=0)) / cell.control_period
    assert (braking < 1.3 * MAX_JOINT_ACCELERATION).all()  # it also makes up for the servo's lag
    cell.close()


def test_a_refused_motion_is_explained_and_the_job_goes_on():
    cell = Workcell(3, 3, belt=False)
    robot = Robot(cell, shield=Shield(operator_x=(0.0, 0.7), operator_y=(-0.7, -0.05)))
    log = EventLog()
    result = run_job(OfflinePlanner(), "put all parts in A", robot, log)
    refused = [e for e in log.events if e.get("result", {}).get("error") == "unsafe"]
    assert refused and "operator area" in refused[0]["result"]["message"]
    assert not result.ok and result.tally["in_bins"].get("A", 0) + result.tally["failed"] == 3
    board = follow(log.events)
    assert board.blocked == len(refused)
    assert any("operator area" in s.detail + s.why for s in board.steps)
    cell.close()


def test_a_job_has_a_limited_number_of_actions(monkeypatch):
    monkeypatch.setattr("workcell.tools.MAX_ACTIONS", 4)
    cell = Workcell(3, 3, belt=False)
    result = run_job(OfflinePlanner(), "put all parts in A", Robot(cell))
    assert not result.ok and "used all of its 4 actions" in result.summary
    assert not cell.attached
    cell.close()


def test_loose_parts_count_where_the_robot_saw_them():
    """The arm may not sweep through one or press a held part onto it, but can always leave."""
    kin = Kinematics(Workcell(0, 1, belt=False).model)
    above, on_it = (kin.inverse((0.45, 0.0, z)).qpos for z in (0.22, 0.05))
    down, up = Trajectory([above, on_it]), Trajectory([on_it, above])

    def problem(motion, x, load=0.0):
        return Shield().check(motion, kin, motion.qpos(0), load,
                              lambda time: np.array([[x, 0.0, 0.02]]))

    assert problem(down, 0.45, load=0.04) == "the held part would hit a loose part"
    lower = Trajectory([above, kin.inverse((0.45, 0.0, 0.03)).qpos])
    assert problem(lower, 0.45) == "the arm would hit a loose part"
    assert problem(lower, 0.52) is None
    assert problem(up, 0.45, load=0.04) is None
    assert Shield().check(lower, kin, above) is None  # nothing is known to be there


def test_a_part_that_lies_against_a_bin_can_be_lifted(kin):
    low = kin.inverse((0.33, 0.287, 0.04)).qpos
    up = Trajectory(kin.straight_path(low, (0.33, 0.287, 0.22)))
    into_the_wall = Trajectory(kin.straight_path(low, (0.33, 0.297, 0.05)))
    assert Shield().check(up, kin, low, 0.04) is None
    assert "wall of bin B" in Shield().check(into_the_wall, kin, low, 0.04)


def test_a_part_that_stands_on_the_wall_of_a_bin_can_only_go_up(kin):
    x, y = BINS["A"].center
    wall, tip = x + BIN_HALF_WIDTH, BIN_WALL_HEIGHT - 0.002 + 0.04  # the cup presses it down a bit
    assert check(kin, (wall, y, tip), (wall, y, tip + 0.06), load=0.04, shield=HIGH) is None
    assert "wall of bin A" in check(
        kin, (wall, y, tip), (wall, y, tip - 0.02), load=0.04, shield=HIGH)
    assert "wall of bin A" in check(  # lower than that: it is no longer on top
        kin, (wall, y, tip - 0.01), (wall, y, tip + 0.06), load=0.04, shield=HIGH)
