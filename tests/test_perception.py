"""Finding and tracking parts from the overhead camera (TASKS.md 2.1).

True positions are used here only to score what the camera pipeline reports.
"""

from dataclasses import replace

import numpy as np
import pytest

from workcell.layout import BELT_X, BINS
from workcell.perception import (
    IMAGE_SIZE,
    Camera,
    Detection,
    SeenPart,
    Tracker,
    detect_parts,
    find_on_a_wall,
)
from workcell.scene import Workcell
from workcell.skills import Robot

IN_VIEW = -0.42  # belt parts are fully out of the feeder from here
BIN_FOR = {"red": "reject", "green": "B", "blue": "A"}


def visible_truth(cell):
    truth = {n: cell.truth_position(n) for n in cell.truth_parts}
    return {n: p for n, p in truth.items() if p[2] > 0 and p[1] > IN_VIEW}


def compare(cell, found):
    """Pair every visible part with the nearest thing found. Returns pairs, missed, extra."""
    left, pairs, missed = list(found), [], []
    for name, position in visible_truth(cell).items():
        near = [f for f in left if np.hypot(f["x"] - position[0], f["y"] - position[1]) < 0.03]
        if not near:
            missed.append(name)
            continue
        best = min(near, key=lambda f: np.hypot(f["x"] - position[0], f["y"] - position[1]))
        left.remove(best)
        pairs.append((name, best, np.hypot(best["x"] - position[0], best["y"] - position[1])))
    return pairs, missed, [f for f in left if f["y"] > IN_VIEW]


@pytest.mark.parametrize("varied", [False, True], ids=["plain", "varied"])
def test_look_over_50_seeds(varied):
    """TASKS.md 2.1: under 1 cm, 98%+ color and shape, belt speed within 5%."""
    parts = right = missed = extra = 0
    errors, speed_errors = [], []
    for seed in range(50):
        cell = Workcell(seed, 8, varied=varied, spawn_interval=4.0)
        cell.run(9.5 + seed % 3)
        pairs, lost, more = compare(cell, Robot(cell).look().details["parts"])
        parts += len(pairs) + len(lost)
        missed += len(lost)
        extra += len(more)
        for name, seen, error in pairs:
            true = cell.truth_parts[name]
            right += (seen["color"], seen["shape"]) == (true.color, true.shape)
            errors.append(error)
            if true.on_belt and cell.truth_position(name)[1] < 0.28:
                speed_errors.append(abs(seen["speed"] / cell.belt_speed - 1))
        cell.close()
    print(f"\n{'varied' if varied else 'plain'} light: color and shape right for {right} of "
          f"{parts} parts, {missed} missed, {extra} false; position error "
          f"{np.mean(errors) * 1000:.1f} mm average, {max(errors) * 1000:.1f} mm worst; "
          f"belt speed error {max(speed_errors):.1%} worst")
    assert right >= 0.98 * parts and extra == 0
    assert max(errors) < 0.01
    assert max(speed_errors) < 0.05


def test_grainy_images():
    right = parts = extra = 0
    for seed in range(10):
        cell = Workcell(seed, 8, varied=True, spawn_interval=4.0)
        cell.run(10)
        noise = np.random.default_rng(seed).normal(0, 12, (IMAGE_SIZE[1], IMAGE_SIZE[0], 3))
        image = np.clip(cell.render("overhead", *IMAGE_SIZE) + noise, 0, 255).astype(np.uint8)
        found = [vars(d) for d in detect_parts(image, Camera(*cell.camera_calibration("overhead")))]
        pairs, lost, more = compare(cell, found)
        parts += len(pairs) + len(lost)
        extra += len(more)
        right += sum((s["color"], s["shape"]) ==
                     (cell.truth_parts[n].color, cell.truth_parts[n].shape) for n, s, _ in pairs)
        cell.close()
    assert right >= 0.95 * parts and extra == 0


def test_bins_and_labels_are_not_parts():
    cell = Workcell(0, 1, belt=False)
    robot = Robot(cell)
    (part,) = robot.look().details["parts"]
    assert robot.pick_part(part["id"]).ok and robot.place("A").ok
    assert robot.look().details["parts"] == []  # the part in the bin is done, not waiting


def test_pixels_and_positions_agree():
    cell = Workcell(0, 1, belt=False)
    camera = Camera(*cell.camera_calibration("overhead"))
    for point in [(0.4, 0.1, 0.02), (0.6, -0.3, 0.0), (BELT_X, 0.2, 0.03)]:
        pixel = camera.to_pixels(np.array(point))[0]
        assert camera.to_plane(pixel, point[2]) == pytest.approx(point[:2], abs=1e-6)


def frames(time, *parts):
    return [(time, [Detection(c, "cube", x, y, belt, 0.95) for c, x, y, belt in parts])]


def test_ids_survive_being_hidden_but_not_being_gone():
    tracker = Tracker()
    tracker.update(frames(0, ("red", 0.4, 0.0, False), ("red", 0.5, 0.1, False)))
    first, second = tracker.parts
    for t in range(1, 6):  # the arm covers the first part
        tracker.update(frames(t, ("red", 0.5, 0.1, False)), hidden=lambda x, y: x < 0.45)
    assert set(tracker.parts) == {first, second}
    tracker.update(frames(6, ("red", 0.401, 0.0, False), ("red", 0.5, 0.1, False)))
    assert set(tracker.parts) == {first, second}
    for t in range(7, 7 + Tracker.FORGET_AFTER):  # in plain view, and not there
        tracker.update(frames(t, ("red", 0.5, 0.1, False)))
    assert set(tracker.parts) == {second}


def test_ids_follow_moving_parts():
    cell = Workcell(3, 6, spawn_interval=6.0)
    robot = Robot(cell)
    cell.run(9)
    before = {p["id"]: p for p in robot.look().details["parts"]}
    moving = [p for p in before.values() if p["speed"] > 0]
    cell.run(2)
    after = {p["id"]: p for p in robot.look().details["parts"]}
    assert moving
    for part in moving:
        assert after[part["id"]]["color"] == part["color"]
        assert after[part["id"]]["y"] > part["y"] + 0.05


def test_unknown_part():
    result = Robot(Workcell(0, 1, belt=False)).pick_part("p99")
    assert not result.ok and result.error == "unknown_part"


@pytest.mark.parametrize("piled_up", [False, True], ids=["usual pace", "piled up"])
def test_sorts_by_color_using_only_the_camera(piled_up):
    correct = total = 0
    for seed in range(4):
        cell = Workcell(seed, 8, varied=True, spawn_interval=4.0 if piled_up else 15.0)
        robot = Robot(cell)
        if piled_up:
            robot.wait(45)
        last_seen = cell.time
        while cell.time - last_seen < 20 and cell.time < 300:
            parts = robot.look().details["parts"]
            if not parts:
                robot.wait(0.5)
                continue
            last_seen = cell.time
            part = max(parts, key=lambda p: (p["speed"] > 0, p["on_belt"], p["y"]))
            if robot.pick_part(part["id"]).ok:
                robot.place(BIN_FOR[part["color"]])
            else:
                robot.wait(1.0)
        total += len(cell.truth_parts)
        correct += sum(cell.truth_bin_of(n) == BIN_FOR[p.color]
                       for n, p in cell.truth_parts.items())
        cell.close()
    print(f"\nsorted by color using only the camera, {'piled up' if piled_up else 'usual pace'}: "
          f"{correct} of {total}")
    assert correct >= 0.95 * total


def test_a_rough_match_in_plain_view_is_not_ignored():
    """A cube that matched its outline by 0.89, not 0.90, once rode past unnoticed."""
    def burst(score):
        return [(t, [Detection("blue", "cube", 0.67, 0.05 * t, True, score)])
                for t in (0.0, 0.2, 0.4, 0.6)]

    tracker = Tracker()
    tracker.update(burst(0.89))
    (part,) = tracker.parts.values()
    assert part.speed == pytest.approx(0.05, abs=0.001)
    tracker = Tracker()
    tracker.update(burst(0.89), hidden=lambda x, y: True)  # half behind the arm: do not trust it
    assert not tracker.parts


def test_a_part_that_was_pushed_keeps_its_id():
    tracker = Tracker()
    tracker.update(frames(0, ("red", 0.4, 0.0, False), ("blue", 0.5, 0.1, False)))
    red, blue = tracker.parts
    tracker.lose(tracker.parts[red])  # the arm looked closely, and it was not there
    tracker.update(frames(1, ("red", 0.48, 0.0, False), ("blue", 0.5, 0.1, False)))
    assert set(tracker.parts) == {red, blue} and tracker.refound == {red}
    tracker.lose(tracker.parts[red])
    tracker.update(frames(2, ("red", 0.4, 0.3, False), ("blue", 0.5, 0.1, False)))
    assert red not in tracker.parts and len(tracker.parts) == 2  # too far: another part


def test_a_queue_that_moves_up_keeps_its_order():
    tracker = Tracker()
    tracker.update(frames(0, ("red", 0.67, 0.24, True), ("red", 0.67, 0.28, True),
                          ("red", 0.67, 0.32, True), ("red", 0.67, 0.36, True)))
    last, third, second, first = tracker.parts
    tracker.forget(first)  # picked up
    tracker.update(frames(1, ("red", 0.67, 0.28, True), ("red", 0.67, 0.32, True),
                          ("red", 0.67, 0.36, True)))
    assert {i: round(p.y, 2) for i, p in tracker.parts.items()} == {
        last: 0.28, third: 0.32, second: 0.36}


def test_does_not_touch_a_part_of_another_color():
    cell = Workcell(0, 1, belt=False)
    robot = Robot(cell)
    (part,) = robot.look().details["parts"]
    other = next(c for c in ("red", "green", "blue") if c != part["color"])
    robot._tracker.parts[part["id"]] = replace(robot._tracker.parts[part["id"]], color=other)
    result = robot.pick_part(part["id"])
    assert result.error == "nothing_there"
    assert f"the {other} part is not" in result.details["message"]
    assert not cell.attached


def test_a_guessed_shape_does_not_replace_one_seen_clearly():
    def seen(time, shape, sure, x=0.40):
        return [(time, [Detection("blue", shape, x, 0.10, False, 0.95, sure)])]

    tracker = Tracker()
    tracker.update(seen(0, "cylinder", True))
    tracker.update(seen(1, "cube", False))  # another blue part touches it
    assert tracker.parts["p1"].shape == "cylinder"
    tracker.lose(tracker.parts["p1"], within=np.inf)
    tracker.update(seen(2, "cube", False, x=0.45))  # also after it was dropped
    assert tracker.parts["p1"].shape == "cylinder"
    tracker.update(seen(3, "cube", True, x=0.45))  # but a clear view counts
    assert tracker.parts["p1"].shape == "cube"


def test_a_part_dropped_on_the_belt_is_known_again_at_its_end():
    """It slows down as it reaches the end, so its speed there says little about the ride."""
    dropped = SeenPart("p1", "blue", "cube", 0.625, -0.055, False, 0.0, 54.1)
    tracker = Tracker()
    tracker.lose(dropped, within=np.inf)
    frames = [(62.1 + 0.15 * i, [Detection("blue", "cube", 0.624, 0.335 + 0.0046 * i, True, 1.0)])
              for i in range(5)]
    tracker.update(frames)
    assert list(tracker.parts) == ["p1"]


def test_a_hidden_part_that_rolled_into_view_is_not_a_new_one():
    tracker = Tracker()
    tracker.parts["p1"] = SeenPart("p1", "red", "cylinder", 0.10, 0.12, False, 0.0, 1.0)
    frames = [(3 + 0.15 * i, [Detection("red", "cylinder", 0.14, 0.16, False, 1.0)])
              for i in range(5)]
    tracker.update(frames, hidden=lambda x, y: x < 0.12)
    assert list(tracker.parts) == ["p1"]


def test_a_part_that_the_belt_took_along_is_not_a_new_one():
    tracker = Tracker()
    tracker.lose(SeenPart("p1", "red", "cube", 0.591, 0.12, False, 0.0, 1.0))
    frames = [(11 + 0.15 * i, [Detection("red", "cube", 0.635, 0.359, True, 1.0)])
              for i in range(5)]
    tracker.update(frames)
    assert list(tracker.parts) == ["p1"]


@pytest.mark.parametrize(("before", "after"), [(0.05, 0.02), (0.02, 0.05)])
def test_a_part_keeps_its_id_when_the_belt_changes_speed_unseen(before, after):
    def seen(start, y, speed):
        return [(start + t, [Detection("red", "cylinder", 0.66, y + speed * t, True, 0.95)])
                for t in (0.0, 0.2, 0.4, 0.6)]

    tracker = Tracker()
    tracker.update(seen(0, -0.40, before))
    assert set(tracker.parts) == {"p1"}
    # Half of the next five seconds at each speed.
    tracker.update(seen(5.6, -0.40 + before * 3.1 + after * 2.5, after))
    assert set(tracker.parts) == {"p1"}
    # But a part that neither speed explains is another one.
    tracker.update(seen(6.6, -0.42, after))
    assert len(tracker.parts) == 2


@pytest.mark.parametrize(("others", "same"), [((), True), ((("red", 0.50, 0.15, False),), False)])
def test_a_dropped_part_is_the_same_one_only_if_no_other_could_be(others, same):
    tracker = Tracker()
    tracker.update(frames(0, ("red", 0.4, 0.0, False)))
    tracker.lose(tracker.parts["p1"], within=np.inf)  # it came off the cup
    tracker.update(frames(1, ("red", 0.45, 0.1, False), *others))
    assert tracker.refound == {"p1"}
    assert tracker.certain == ({"p1"} if same else set())


@pytest.mark.parametrize(("seed", "poses"), [  # one of them leans on the edge of the belt
    (117, [(0.6374, 0.3065, 0.9799, 0.1997), (0.6036, 0.2748, 0.7838, 0.6211)]),
    (130, [(0.6250, 0.3176, 0.8780, 0.4786), (0.5834, 0.2999, 0.8682, 0.4962)]),
])
def test_tells_two_touching_parts_of_one_color_apart(seed, poses):
    cell = Workcell(seed, 3, varied=True, spawn_interval=500)
    names = list(cell.truth_parts)[:2]
    camera = Camera(*cell.camera_calibration("overhead"))
    cell.run(0.1)
    for name, (x, y, w, z) in zip(names, poses):
        joint = cell.data.joint(f"{name}_free")
        joint.qpos[:], joint.qvel[:] = (x, y, 0.0325, w, 0, 0, z), 0
    cell.run(0.15)
    color = cell.truth_parts[names[0]].color
    assert cell.truth_parts[names[1]].color == color
    found = [d for d in detect_parts(cell.render("overhead", *IMAGE_SIZE), camera)
             if d.color == color]
    for name in names:
        x, y, _ = cell.truth_position(name)
        assert any(np.hypot(d.x - x, d.y - y) < 0.012 for d in found)


def test_parts_inside_a_bin_do_not_stand_on_its_wall():
    cell = Workcell(4, 3, varied=True, belt=False)
    camera = Camera(*cell.camera_calibration("overhead"))
    for name, bin_ in zip(cell.truth_parts, BINS.values()):
        joint = cell.data.joint(f"{name}_free")
        joint.qpos[:3], joint.qvel[:] = (*bin_.center, 0.03), 0
    cell.run(0.4)
    image = cell.render("overhead", *IMAGE_SIZE)
    assert [find_on_a_wall(image, camera, color) for color in BIN_FOR] == [None] * 3


def test_a_lost_belt_part_keeps_its_id_when_the_belt_changed_speed():
    def burst(start, y, speed):
        return [(start + t, [Detection("red", "cube", 0.66, y + speed * t, True, 0.95)])
                for t in (0.0, 0.2, 0.4, 0.6)]

    tracker = Tracker()
    tracker.update(burst(0.0, -0.1, 0.05))
    (part,) = tracker.parts
    tracker.lose(tracker.parts[part])  # it was not where the arm wanted to meet it
    tracker.update(burst(8.0, 0.13, 0.025))
    assert set(tracker.parts) == {part}
    tracker.lose(tracker.parts[part])
    tracker.update(burst(9.0, -0.3, 0.025))  # a new one, further back
    assert part not in tracker.parts and len(tracker.parts) == 1


def test_a_dropped_part_is_certain_even_if_a_new_one_arrives_on_the_belt():
    tracker = Tracker()
    tracker.update(frames(0, ("red", 0.4, 0.0, False)))
    (part,) = tracker.parts
    tracker.lose(tracker.parts[part], within=np.inf)  # it came off the cup
    tracker.update(frames(1, ("red", 0.5, 0.15, False), ("red", 0.66, -0.4, True)))
    assert len(tracker.parts) == 2 and tracker.certain == {part}
    tracker.lose(tracker.parts[part], within=np.inf)
    tracker.update(frames(2, ("red", 0.45, 0.1, False), ("red", 0.5, -0.1, False),
                          ("red", 0.66, -0.35, True)))
    assert not tracker.certain  # either of the two on the table could be it


@pytest.mark.parametrize(("x", "certain"), [(0.52, False), (0.36, True)])
def test_a_hidden_part_counts_only_if_it_could_have_rolled_there(x, certain):
    tracker = Tracker()
    tracker.update(frames(0, ("red", x, 0.0, False), ("red", 0.5, 0.2, False)))
    hidden, dropped = tracker.parts
    tracker.lose(tracker.parts[dropped], within=np.inf)
    tracker.update(frames(1, ("red", 0.5, 0.12, False)), hidden=lambda a, b: b < 0.05)
    assert tracker.refound == {dropped} and tracker.certain == ({dropped} if certain else set())


def test_two_parts_that_bumped_into_each_other_may_have_changed_places():
    """From the belt stress test (seed 33000): a scratched part got the name of a good one."""
    def seen(time, *parts):
        return [(time + t, [Detection("blue", "cylinder", x, y + v * t, True, 0.95)
                            for x, y, v in parts]) for t in (0.0, 0.2, 0.4, 0.6)]

    tracker = Tracker()
    tracker.update(seen(0, (0.6675, 0.25, 0.08), (0.6622, 0.09, 0.08)))
    tracker.update(seen(11.3, (0.7026, 0.359, 0.0), (0.6205, 0.316, 0.0)))
    assert set(tracker.parts) == tracker.refound == {"p1", "p2"}
    tracker.refound.clear()
    tracker.update(seen(20, (0.7026, 0.359, 0.0), (0.6205, 0.316, 0.0)))  # lying still
    assert set(tracker.parts) == {"p1", "p2"} and not tracker.refound
