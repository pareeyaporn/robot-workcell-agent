import numpy as np
import pytest

from workcell import kinematics
from workcell.kinematics import Kinematics, Trajectory
from workcell.layout import HOME_QPOS
from workcell.scene import Workcell


@pytest.fixture(scope="module")
def kin():
    return Kinematics(Workcell(0, 0, belt=False).model)


@pytest.mark.parametrize("with_yaw", [False, True])
def test_reaches_random_targets(kin, with_yaw):
    """TASKS.md 1.3: 95%+ of 200 random reachable targets within 5 mm, cup pointing down."""
    rng = np.random.default_rng(0)
    hits = 0
    for _ in range(200):
        radius, angle = rng.uniform(0.30, 0.72), rng.uniform(-2, 2)
        target = [radius * np.cos(angle), radius * np.sin(angle), rng.uniform(0.02, 0.40)]
        yaw = rng.uniform(-np.pi, np.pi) if with_yaw else None
        solution = kin.inverse(target, yaw)
        tip, rotation = kin.forward(solution.qpos)
        assert (solution.qpos >= kin.lower).all() and (solution.qpos <= kin.upper).all()
        good = np.linalg.norm(tip - target) < 0.005 and rotation[2, 2] < -0.999
        if with_yaw:
            good = good and rotation[:2, 0] @ [np.cos(yaw), np.sin(yaw)] > 0.999
        assert good or not solution.ok  # never claims a success that is not one
        hits += good
    print(f"\nTargets reached within 5 mm: {hits} of 200")
    assert hits / 200 >= 0.95


@pytest.mark.parametrize("target", [(1.2, 0, 0.2), (0.5, 0, 1.5), (0, 0, 0.1)])
def test_unreachable_targets_are_reported(kin, target):
    assert not kin.inverse(target).ok


def test_straight_path_is_straight(kin):
    start = kin.inverse((0.45, 0.1, 0.22)).qpos
    path = kin.straight_path(start, (0.45, 0.1, 0.03))
    motion = Trajectory(path)
    tips = np.array([kin.forward(motion.qpos(t))[0] for t in np.linspace(0, motion.duration, 100)])
    assert np.abs(tips[:, :2] - [0.45, 0.1]).max() < 0.002
    assert (np.diff(tips[:, 2]) < 1e-4).all()  # always downward
    assert tips[-1, 2] == pytest.approx(0.03, abs=0.001)


def test_trajectory_is_smooth_and_within_limits(kin):
    goal = kin.inverse((0.5, 0.3, 0.2)).qpos
    motion = Trajectory([HOME_QPOS, goal])
    np.testing.assert_allclose(motion.qpos(0), HOME_QPOS)
    np.testing.assert_allclose(motion.qpos(motion.duration), goal)
    times = np.linspace(0, motion.duration, 500)
    speeds = np.array([motion.qvel(t) for t in times])
    assert np.abs(speeds[[0, -1]]).max() < 0.01  # at rest at both ends
    allowed = kinematics.SPEED_FRACTION * kinematics.MAX_JOINT_SPEED
    assert (np.abs(speeds) <= 1.01 * allowed).all()
    assert Trajectory([HOME_QPOS, goal], min_duration=9).duration == 9
