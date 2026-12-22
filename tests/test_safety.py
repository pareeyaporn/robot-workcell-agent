import numpy as np
import pytest

from workcell.kinematics import Kinematics, Trajectory
from workcell.layout import HOME_QPOS
from workcell.safety import Shield
from workcell.scene import Workcell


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
