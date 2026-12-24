"""Checking parts for damage with the wrist camera (TASKS.md 2.2)."""

import numpy as np

from workcell.bench import score_inspector, take_close_ups
from workcell.inspection import CROP_PIXELS, CROP_WIDTH, check_close_up
from workcell.layout import CUBE_HALF_WIDTH, CYLINDER_RADIUS
from workcell.scene import Workcell
from workcell.skills import Robot


def test_simple_check_on_200_close_ups():
    """Unseen scenes: the check was tuned on seeds 1000 to 1035."""
    score = score_inspector(check_close_up, take_close_ups(range(5000, 5020)))
    print(f"\ntable: {score['found']} of {score['damaged']} damaged parts found, "
          f"{score['false_alarms']} false alarms in {score['close_ups']} close-ups, "
          f"type right for {score['type_right']}")
    assert score["close_ups"] == 200
    assert score["precision"] >= 0.95 and score["recall"] >= 0.95


def test_simple_check_on_the_moving_belt():
    score = score_inspector(check_close_up, take_close_ups(range(5100, 5112), belt=True))
    print(f"\nmoving belt: {score['found']} of {score['damaged']} damaged parts found, "
          f"{score['false_alarms']} false alarms in {score['close_ups']} close-ups")
    assert score["close_ups"] >= 45
    assert score["precision"] >= 0.9 and score["recall"] >= 0.9


def test_inspect_needs_an_empty_cup_and_a_known_part():
    robot = Robot(Workcell(0, 2, belt=False))
    first, second = (p["id"] for p in robot.look().details["parts"])
    assert robot.inspect("p99").error == "unknown_part"
    assert robot.pick_part(first).ok
    assert robot.inspect(second).error == "already_holding"


def test_notices_that_a_part_is_gone():
    cell = Workcell(0, 1, belt=False)
    robot = Robot(cell)
    (part,) = robot.look().details["parts"]
    joint = cell.data.joint("part_0_free")
    joint.qpos[:2] = np.array(joint.qpos[:2]) + [0.08, 0.0]  # someone moves it
    assert robot.inspect(part["id"]).error == "not_seen"
    (found,) = robot.look().details["parts"]
    assert found["id"] == part["id"] and found["refound"] and robot.inspect(found["id"]).ok


def test_picks_a_part_that_the_arm_hides_after_a_close_up():
    """From a job that failed: the part stops at the end of the belt, right under the arm."""
    cell = Workcell(5006, 8, varied=True)
    robot = Robot(cell)
    robot.wait(52.6)
    (part,) = [p["id"] for p in robot.look().details["parts"] if p["speed"] > 0]
    assert robot.inspect(part).ok
    robot.wait(1.6)  # an AI planner thinks
    results = [robot.pick_part(part).error]
    if results[0]:
        robot.look()
        robot.wait(2.0)
        results.append(robot.pick_part(part).error)
    assert results[-1] is None, results


def test_simple_check_on_damage_it_was_not_built_for():
    """Records its limits: it misses most stains, and takes most labels for damage."""
    score = score_inspector(check_close_up, take_close_ups(range(5200, 5206), harder=True))
    print(score["called"])
    assert set(score["called"]) == {"nothing", "stain", "dent", "label", "dot"}
    assert score["called"]["nothing"].get("damaged", 0) == 0


def test_sunlight_beside_a_shadow_is_not_a_mark():
    """Blue in the sun is brighter than the image can show, so it looked pale: a false scratch."""
    image = np.full((384, 384, 3), (120, 110, 105), np.uint8)
    row, column = np.mgrid[:384, :384] - 192
    face = np.hypot(row, column) < CROP_PIXELS * CYLINDER_RADIUS / CROP_WIDTH
    image[face] = (48, 75, 165)
    image[face & (row < -110)] = (100, 150, 255)  # the same paint, twice as bright
    assert not check_close_up(image).defect
    scratched = image.copy()
    scratched[face & (abs(row - 20) < 5) & (abs(column) < 60)] = (150, 160, 200)
    assert check_close_up(scratched).type == "scratch"
    sunny = np.where(face[..., None], (100, 150, 255), image).astype(np.uint8)
    sunny[face & (abs(row) < 12) & (abs(column) < 12)] = (200, 215, 255)  # a chip in full sun
    assert check_close_up(sunny).defect


def test_the_edge_of_a_face_in_the_sun_is_not_a_scratch():
    """From the belt stress test (seed 33003): there the paint blends into the dark side."""
    image = np.full((384, 384, 3), 250, np.uint8)
    row, column = np.mgrid[:384, :384] - 192
    half = CROP_PIXELS * CUBE_HALF_WIDTH / CROP_WIDTH
    for seen in (1.0, 0.9, 0.88, 0.86):  # the outline does not always fit exactly
        face = (row > -half * seen) & (row < half) & (abs(column) < half)
        image[(abs(column) < half) & (row < 0) & (row > -half - 25)] = (35, 50, 120)  # its side
        image[face] = (63, 88, 210)
        image[face & (row < -20)] = (110, 145, 255)
        assert not check_close_up(image).defect
    image[face & (abs(row + 60) < 5) & (abs(column) < 60)] = (190, 205, 255)
    assert check_close_up(image).type == "scratch"


def test_a_touching_part_in_a_lighter_shade_is_not_a_mark():
    image = np.full((384, 384, 3), (56, 60, 68), np.uint8)
    row, column = np.mgrid[:384, :384] - 192
    radius = CROP_PIXELS * CYLINDER_RADIUS / CROP_WIDTH
    face = np.hypot(row, column) < radius
    image[face] = (31, 78, 255)
    beside = np.hypot(row - 100, column - 210) < radius
    image[beside] = (83, 112, 255)  # it covers a little of the face
    assert (face & beside).sum() > 300 and not check_close_up(image).defect
    image[face & (abs(row + 30) < 5) & (abs(column) < 60)] = (150, 160, 255)
    assert check_close_up(image).type == "scratch"


def test_a_round_part_in_the_sun_is_not_chipped():
    """The scene where the check for sunlight was tried first."""
    ups = [c for c in take_close_ups([44202]) if c.part.color == "red" and not c.part.defect]
    assert ups and not any(check_close_up(c.image).defect for c in ups)
