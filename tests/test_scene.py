import mujoco
import numpy as np
import pytest

from workcell import layout
from workcell.layout import BELT_X, BINS, PART_HALF_HEIGHT
from workcell.scene import Workcell
from workcell.skills import Robot


@pytest.fixture
def cell():
    cells = []

    def make(*args, **kwargs):
        cells.append(Workcell(*args, **kwargs))
        return cells[-1]

    yield make
    for c in cells:
        c.close()


def place(cell, name, position):
    """Teleport a part (tests only)."""
    joint = cell.data.joint(f"{name}_free")
    joint.qpos = [*position, 1, 0, 0, 0]
    joint.qvel = 0
    mujoco.mj_forward(cell.model, cell.data)


def under_cup(cell, gap):
    x, y, z = cell.data.site("cup_tip").xpos
    return x, y, z - PART_HALF_HEIGHT - gap


def point_arm_down(cell):
    pose = [0, 0, 0, -np.pi / 2, 0, np.pi / 2, -np.pi / 4]
    cell.data.qpos[:7] = cell.data.ctrl[:7] = pose
    mujoco.mj_forward(cell.model, cell.data)


@pytest.mark.parametrize("camera", ["overhead", "wrist", "front"])
def test_same_seed_renders_identical_images(cell, camera):
    images = []
    for _ in range(2):
        c = cell(seed=7, n_parts=8)
        first = c.render(camera).copy()
        c.run(5)
        images.append((first, c.render(camera).copy()))
    np.testing.assert_array_equal(images[0][0], images[1][0])
    np.testing.assert_array_equal(images[0][1], images[1][1])
    assert images[0][0].std() > 5  # not a blank image


def test_reset_matches_a_new_cell(cell):
    used = cell(seed=1, n_parts=4)
    used.run(1)
    used.reset(seed=7, n_parts=8)
    np.testing.assert_array_equal(
        used.render("overhead"), cell(seed=7, n_parts=8).render("overhead")
    )


def test_different_seeds_differ(cell):
    a, b = cell(seed=1), cell(seed=2)
    assert not np.array_equal(a.render("overhead"), b.render("overhead"))


def test_part_mix(cell):
    c, parts = cell(0, 8), []  # one cell, reset: keeping 100 of them takes over 2 GB
    for seed in range(100):
        c.reset(seed, 8)
        parts += c.truth_parts.values()
    assert {p.color for p in parts} == set(layout.COLORS)
    assert {p.shape for p in parts} == set(layout.SHAPES)
    assert {p.defect for p in parts} == {None, *layout.DEFECTS}
    assert 0.20 < np.mean([p.defect is not None for p in parts]) < 0.30


def test_scene_is_stable(cell):
    """Table parts stay put, and the arm holds its pose without touching anything."""
    for seed in range(10):
        c = cell(seed, 8, belt=False)
        before = {n: c.truth_position(n) for n in c.truth_parts}
        c.run(2)
        for name, start in before.items():
            assert np.linalg.norm(c.truth_position(name) - start) < 0.001
        np.testing.assert_allclose(c.data.qpos[:7], layout.HOME_QPOS, atol=0.005)
        part_bodies = {c.model.body(n).id for n in c.truth_parts}
        for contact in c.data.contact[: c.data.ncon]:
            assert part_bodies & {int(b) for b in c.model.geom_bodyid[contact.geom]}


def test_belt_delivers_parts_on_schedule(cell):
    c = cell(seed=3, n_parts=6, belt_speed=0.05, spawn_interval=4.0)
    names = [n for n, p in c.truth_parts.items() if p.on_belt]
    assert len(names) == 3
    c.run(3)
    assert c.truth_position(names[0])[2] > 0 > c.truth_position(names[1])[2]
    c.run(6)
    for name in names:
        travelled = 0.05 * (9 - c.truth_parts[name].spawn_time)
        x, y, z = c.truth_position(name)
        assert y == pytest.approx(layout.BELT_SPAWN_Y + travelled, abs=0.003)
        assert abs(x - BELT_X) < 0.03 and z > 0


def test_parts_stop_at_the_end_of_the_belt(cell):
    c = cell(seed=3, n_parts=6, spawn_interval=4.0)
    c.run(45)
    for name, part in c.truth_parts.items():
        x, y, z = c.truth_position(name)
        assert z > 0.015, f"{name} fell off"
        if part.on_belt:
            assert abs(x - BELT_X) < layout.BELT_HALF_WIDTH and y < layout.BELT_Y[1]


def test_overhead_camera_sees_every_part_position(cell):
    c = cell(0, 1, belt=False)
    geom = c.model.geom("part_0_body").id
    with mujoco.Renderer(c.model, 480, 640) as renderer:
        renderer.enable_segmentation_rendering()
        for x in [*np.linspace(*layout.PARTS_X, 4), BELT_X]:
            for y in np.linspace(*layout.PARTS_Y, 5):
                place(c, "part_0", (x, y, PART_HALF_HEIGHT))
                renderer.update_scene(c.data, "overhead")
                assert (renderer.render()[..., 0] == geom).sum() > 200


def test_suction_needs_contact(cell):
    c = cell(0, 1, belt=False)
    point_arm_down(c)
    place(c, "part_0", under_cup(c, gap=0.005))
    assert not c.suction_on()
    assert not c.attached


@pytest.mark.parametrize("seed", range(4))
def test_suction_holds_moves_and_releases(cell, seed):
    c = cell(seed, 1, belt=False)
    point_arm_down(c)
    place(c, "part_0", under_cup(c, gap=-0.0005))
    assert c.suction_on() and c.attached

    def offset():
        return np.linalg.norm(c.truth_position("part_0") - c.data.site("cup_tip").xpos)

    c.data.ctrl[0] = 0.6
    c.run(2)
    assert c.data.site("cup_tip").xpos[1] > 0.2  # the arm really moved
    assert offset() == pytest.approx(PART_HALF_HEIGHT, abs=0.003)

    c.suction_off()
    assert not c.attached
    c.run(1)
    assert c.truth_position("part_0")[2] < 0.05


@pytest.mark.parametrize("name", BINS)
def test_dropped_part_lands_in_bin(cell, name):
    c = cell(0, 1, belt=False)
    assert c.truth_bin_of("part_0") is None
    place(c, "part_0", (*BINS[name].center, 0.12))
    c.run(1)
    assert c.truth_bin_of("part_0") == name


@pytest.mark.parametrize(
    "kwargs", [{"n_parts": -1}, {"n_parts": 60, "belt": False},
               {"belt_speed": 0.05, "spawn_interval": 1.0}]
)
def test_impossible_scenes_are_rejected(kwargs):
    with pytest.raises(ValueError):
        Workcell(**kwargs)


def test_harder_scenes_have_new_damage_and_harmless_marks(cell):
    hard = [cell(seed, 10, belt=False, harder=True) for seed in range(4)]
    parts = [p for c in hard for p in c.truth_parts.values()]
    assert {p.defect for p in parts} <= {None, *layout.HARD_DEFECTS}
    assert {p.mark for p in parts} == {None, *layout.HARD_DEFECTS, *layout.HARMLESS_MARKS}
    assert all(p.defect is None for p in parts if p.mark in layout.HARMLESS_MARKS)
    again = cell(0, 10, belt=False, harder=True)
    assert np.array_equal(hard[0].render("overhead", 160, 120), again.render("overhead", 160, 120))


def test_the_cup_holds_the_part_that_it_covers_most():
    cell = Workcell(0, 2, belt=False)
    Robot(cell)._move_above(0.45, 0.0)  # the cup points straight down
    lip = cell.data.geom_xpos[cell._cup_geom].copy()
    for near in (0, 1):
        for i, side in ((0, -1), (1, 1)):  # the cup touches both, one only with its edge
            joint = cell.data.joint(f"part_{i}_free")
            joint.qpos[:3] = lip + [side * (0.012 if i == near else 0.030), 0, -0.0275]
            joint.qpos[3:7] = [1, 0, 0, 0]
        mujoco.mj_forward(cell.model, cell.data)
        touching = {int(g) for c in cell.data.contact[: cell.data.ncon] for g in c.geom
                    if cell._cup_geom in c.geom} & set(cell._part_of_geom)
        assert len(touching) == 2
        assert cell._touched_part() == f"part_{near}"
    cell.close()
