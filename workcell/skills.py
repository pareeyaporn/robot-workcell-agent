"""Robot skills the agent can call: look, inspect, pick, place, home, report (TASKS.md 1.4).

They work on the table and on the moving belt. Skills use only what a real robot could sense:
its cameras, its joints, the cup's vacuum, and a part counter in each bin (see cell.py).
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from typing import Any, NoReturn

import numpy as np

from workcell.cell import Cell
from workcell.inspection import (
    CLOSE_UP_SIZE,
    InspectionError,
    Inspector,
    check_close_up,
    color_share,
    crop_close_up,
    shows_part,
)
from workcell.kinematics import (
    LOOSE_PART,
    MAX_JOINT_ACCELERATION,
    BeltCatch,
    Kinematics,
    Trajectory,
)
from workcell.layout import (
    BELT_TOP,
    BIN_HALF_WIDTH,
    BIN_WALL_HEIGHT,
    BINS,
    CUBE_HALF_WIDTH,
    HOME_QPOS,
    MIN_PART_SPACING,
    PART_HALF_HEIGHT,
    PARTS_X,
    PARTS_Y,
    Numbers,
)
from workcell.perception import (
    BELT_END,
    IMAGE_SIZE,
    Camera,
    SeenPart,
    Tracker,
    check_camera,
    detect_parts,
    find_on_a_wall,
    is_clear,
    lid_closed,
    looks_like_a_cube,
)
from workcell.safety import HELD_RADIUS, Shield

TRAVEL_HEIGHT = 0.22  # cup tip height when moving across the table
APPROACH_HEIGHT = 0.07  # where the slow final approach to a part begins
LOWEST_PICK = 0.028  # lower than any part's top: reaching it means nothing is there
CHECK_HEIGHT = 0.12  # cup tip height below which the wrist camera checks what is under it
CENTERED = 0.85  # how much of a ring around the cup's target must have the part's color
SHAPE_CLEAR = 0.06  # see looks_like_a_cube: when it is clear that the shape is another one
APPROACH_SPEED = 0.06  # m/s, on average
SEARCH_SPEED = 0.015  # m/s, when no part was where its top should be
PRESS = 0.001  # aim slightly below the part's top, to be sure of touching it
STOP_TIME = 0.06  # seconds to ease to a stop at least, and longer if the arm moves fast
BRAKING = 0.8  # how much of the joints' acceleration limits an early stop may use
PART_HEIGHT = 2 * PART_HALF_HEIGHT
CLEAR_WITHIN = 12.0  # seconds to keep trying for a clear overhead picture
CATCH_Y = (-0.34, 0.34)  # the stretch of belt where moving parts are caught
CATCH_HOVER = 0.16  # cup tip height while waiting for a moving part
LOOK_FRAMES = 5  # images per look, to measure how fast parts move
LOOK_INTERVAL = 0.15  # seconds between them
INSPECT_HEIGHT = 0.15  # cup tip height while the wrist camera looks at a part
QUEUE_Y = 0.20  # beyond this, parts may be waiting at the end of the belt
FALL_TIME = 0.19  # seconds that a part takes to fall from travel height to the table
# Where to pause beside a bin before going in, seen from its center, and points on the way there.
ENTRIES = [(dx, dy) for dx in (0.0, 0.06, 0.10) for dy in (-0.14, -0.12)]
DETOURS: list[tuple[tuple[float, float], ...]] = [
    (), ((0.55, 0.18),), ((0.60, 0.12),), ((0.45, 0.15),)]
FROM_FURTHER_OUT = (1.2, 1.4)  # where to fold over from, as multiples of the distance
SERVO_LAG = 0.1  # seconds; the arm's damping gain divided by its stiffness gain


@dataclass(frozen=True)
class SkillResult:
    """Whether a skill worked in the simulation, and if not, why."""

    ok: bool
    error: str | None = None  # a short code, for the agent to act on
    details: dict = field(default_factory=dict)


class _Failed(Exception):
    def __init__(self, error: str, **details: Any) -> None:
        super().__init__(error)
        self.result = SkillResult(False, error, details)


class Stopped(Exception):
    """The operator stopped the robot. It holds still, with whatever is in its cup."""


class Robot:
    """The arm, controlled through skills. Each skill runs until it finishes or fails.

    `on_step` is called after every control update, for example to record video. `inspector`
    judges close-ups; the default is a simple image check that needs no AI. Once `should_stop`
    returns True, the arm comes to rest and the skill raises `Stopped`.
    """

    def __init__(
        self, cell: Cell, shield: Shield = Shield(),
        on_step: Callable[[], None] | None = None, inspector: Inspector = check_close_up,
        should_stop: Callable[[], bool] = lambda: False,
    ):
        self.cell = cell
        self.shield = shield
        self.on_step = on_step
        self.inspector = inspector  # turns a close-up image into a Verdict
        self.should_stop = should_stop
        self.close_up: np.ndarray | None = None  # the last one taken
        self._motion: tuple[Trajectory, float] | None = None  # being followed, and how far
        self._start_scene()

    def _start_scene(self) -> None:
        self._kinematics = Kinematics(self.cell.model)
        self._camera = Camera(*self.cell.camera_calibration("overhead"))
        self._tracker = Tracker()
        self._held: SeenPart | None = None  # the part in the cup, if `look` had found it
        self._counts = {name: self.cell.bin_count(name) for name in BINS}  # that it knows of
        self._way_back: list[Trajectory] = []  # out of an unusual posture
        self._way_down: list[np.ndarray] = []  # in that posture
        self._target: str | None = None  # the part that the cup is meant to touch

    def path_ahead(self, points: int = 24) -> np.ndarray:
        """Where the cup will go in the motion that is under way, for showing to people."""
        if self._motion is None:
            return np.empty((0, 3))
        trajectory, moment = self._motion
        return np.array([self._kinematics.forward(trajectory.qpos(t))[0]
                         for t in np.linspace(moment, trajectory.duration, points)])

    def held_at(self) -> np.ndarray:
        """The center of a part in the cup, for showing to people."""
        return self._kinematics.forward(self._qpos)[0] - (0, 0, PART_HEIGHT / 2)

    # --- skills ---------------------------------------------------------------------

    def look(self) -> SkillResult:
        """Find the parts on the table and belt with the overhead camera.

        `details["parts"]` lists them, each with an id that stays the same from look to
        look. Parts that the arm hides are remembered, with `visible` set to False. A part with
        `refound` was lost for a while: it may be another one that looks the same, unless
        `same_part` is set.
        `fell_in` lists parts that came off the cup earlier and dropped into a bin since.
        `was_unclear` says that some pictures were too blurred or noisy and were taken again, and
        `camera_moved` that the camera is not where it was, which is now taken into account.
        """
        result = self._run(self._look)
        for part in result.details.get("parts", []):
            if part["id"] in self._tracker.refound:
                part["refound"] = True
                if part["id"] in self._tracker.certain:
                    part["same_part"] = True
        self._tracker.refound.clear()
        self._tracker.certain.clear()
        return result

    def pick_part(self, part_id: str) -> SkillResult:
        """Pick up a part found by `look`, wherever it has moved to since."""
        return self._run(self._pick_part, part_id)

    def inspect(self, part_id: str) -> SkillResult:
        """Check a part found by `look` for damage, with a close-up from the wrist camera.

        A part on the moving belt is followed while the picture is taken.
        """
        return self._run(self._inspect, part_id)

    def home(self) -> SkillResult:
        """Fold the arm back, so that the overhead camera sees the whole table."""
        return self._run(self._home)

    def pick(
        self, x: float, y: float, speed: float = 0.0, seen_at: float | None = None
    ) -> SkillResult:
        """Pick up the part at (x, y) and lift it.

        For a part moving along the belt, give its `speed` in m/s, and in `seen_at` the
        time when it was at (x, y), if that is not now. The arm meets it further along.
        """
        near = {p.id: float(np.hypot(p.position_at(self.cell.time)[0] - x,
                                     p.position_at(seen_at or self.cell.time)[1] - y))
                for p in self._tracker.parts.values()}
        self._target = min(near, key=lambda i: near[i]) if min(
            near.values(), default=1.0) < PART_HEIGHT else None
        try:
            if speed:
                return self._run(self._catch, x, y, speed, seen_at)
            return self._run(self._pick, x, y)
        finally:
            self._target = None

    def place(self, bin_name: str) -> SkillResult:
        """Put the held part into a bin: "A", "B" or "reject"."""
        return self._run(self._place, bin_name)

    def put_back(self) -> SkillResult:
        """Put the held part down on a free spot on the table, for when nobody can say which
        bin it belongs in."""
        return self._run(self._put_back)

    def position_of(self, part_id: str) -> tuple[float, float]:
        """Where a part found by `look` should be now."""
        return self._tracker.parts[part_id].position_at(self.cell.time)

    def wait(self, seconds: float) -> None:
        """Hold still while the simulation runs."""
        self._wait(seconds)

    def while_running(self, think: Callable) -> Any:
        """Call a slow function, such as an AI request, while the simulation keeps going.

        The cell does not stop for the robot to think: simulated time passes as fast as real
        time does.
        """
        self.thinking_seconds = 0.0
        pool = ThreadPoolExecutor(1)
        try:
            started = time.monotonic()
            answer = pool.submit(think)
            simulated = 0.0
            while not answer.done():
                behind = time.monotonic() - started - simulated
                if behind > 0:
                    self._wait(0.02)
                    simulated += 0.02
                else:
                    time.sleep(0.005)
            self.thinking_seconds = time.monotonic() - started
            return answer.result()
        finally:
            pool.shutdown(wait=False)  # when stopped, do not wait for the answer

    def _run(self, skill: Callable, *args: Any) -> SkillResult:
        if self._kinematics.source is not self.cell.model:  # the scene was reset
            self._start_scene()
        started = self.cell.time
        try:
            details = skill(*args)
        except _Failed as failure:
            return failure.result
        return SkillResult(True, None, {**details, "seconds": round(self.cell.time - started, 2)})

    def _look(self) -> dict:
        frames: list[tuple[float, list]] = []
        notes: dict[str, bool] = {}
        self._tracker.recheck_walls()
        fell_in = self._late_arrivals()
        give_up = self.cell.time + CLEAR_WITHIN
        while len(frames) < LOOK_FRAMES:
            if frames:
                self._wait(LOOK_INTERVAL)
            while not is_clear(image := self.cell.render("overhead", *IMAGE_SIZE)):
                if self.cell.time > give_up:
                    raise _Failed("camera_unclear", message="the overhead picture is not clear")
                notes["was_unclear"] = True
                frames.clear()  # how fast parts move is measured over evenly spaced pictures
                self._wait(0.25)
            moved = check_camera(image, self._camera)
            if moved:
                self._camera, notes["camera_moved"] = moved, True
                frames.clear()
            found = detect_parts(image, self._camera)
            if self.cell.attached:  # the part in the cup is not on the table
                found = [d for d in found if not self._hidden(d.x, d.y, cup_only=True)]
            frames.append((self.cell.time, found))
        self._tracker.update(frames, self._hidden)
        now = self.cell.time
        for part in self._tracker.off_the_cup():
            spot = find_on_a_wall(image, self._camera, part.color)
            if spot and not self._hidden(*spot):
                self._tracker.on_a_wall(part, *spot, BIN_WALL_HEIGHT, now)
        parts = []
        for part in self._tracker.parts.values():
            x, y = part.position_at(now)
            parts.append({
                "id": part.id, "color": part.color, "shape": part.shape,
                "x": round(x, 4), "y": round(y, 4), "on_belt": part.on_belt,
                "speed": round(part.speed, 4), "visible": part.seen_at == now,
                **({"note": "stands on the wall of a bin, where it can be picked up"}
                   if part.raised else {}),
            })
        return {"parts": parts, **notes, **({"fell_in": fell_in} if fell_in else {})}

    def _late_arrivals(self) -> dict[str, str]:
        """Parts that came off the cup earlier, and have dropped into a bin since: for example
        from its closed lid, when that opened. Each with its bin."""
        found = {}
        for name in BINS:
            while self.cell.bin_count(name) > self._counts[name]:
                self._counts[name] += 1
                part_id = self._tracker.fell_into_a_bin()
                if part_id:
                    found[part_id] = name
        return found

    def _hidden(self, x: float, y: float, cup_only: bool = False) -> bool:
        """Whether the arm is between the overhead camera and a point on the table."""
        arm = self._kinematics.arm_points(self._qpos)
        if cup_only:
            arm = arm[-1:]
        else:  # fill in between the joints
            arm = np.vstack([a + (b - a) * t for a, b in zip(arm, arm[1:])
                             for t in (0.0, 0.25, 0.5, 0.75)] + [arm[-1]])
        eye, spot = self._camera.position, np.array([x, y, PART_HALF_HEIGHT])
        sight = (spot - eye) / np.linalg.norm(spot - eye)
        offset = arm - eye
        distance = np.linalg.norm(offset - np.outer(offset @ sight, sight), axis=1)
        return bool(distance.min() < (0.05 if cup_only else 0.10))

    def _known(self, part_id: str) -> SeenPart:
        part = self._tracker.parts.get(part_id)
        if part is None:
            raise _Failed("unknown_part", message="look again to see which parts are there",
                          part=part_id, known=list(self._tracker.parts))
        if part.speed and part.position_at(self.cell.time)[1] > QUEUE_Y:
            # It may have stopped behind other parts since it was seen: check.
            self._look()
            part = self._tracker.parts.get(part_id, part)
            if part.seen_at != self.cell.time and not self.cell.attached:
                self._home()  # the arm itself may hide it from the overhead camera
                self._look()
                part = self._tracker.parts.get(part_id, part)
        if part_id in self._tracker.refound:
            raise _Failed("not_seen", message="the part has moved; look again", part=part_id)
        return part

    def _inspect(self, part_id: str, moved: bool = False) -> dict:
        part = self._known(part_id)
        if self.cell.attached:
            raise _Failed("already_holding", message="the held part blocks the wrist camera")
        self._rise()
        top = (BELT_TOP if part.on_belt else part.raised) + PART_HEIGHT
        if part.speed and part.position_at(self.cell.time)[1] < BELT_END:
            image = self._photograph_moving(part, top)
        else:
            x, y = part.position_at(self.cell.time)
            try:
                tip = self._aim_wrist_camera(x, y, top)
                folded = not self._reaches(*tip)
            except _Failed:
                folded = True
            if folded:
                try:
                    self._fold_over(x, y, INSPECT_HEIGHT, look_at=top)
                except _Failed as failure:
                    if moved or failure.result.error != "unreachable":
                        raise
                    # The cup may still get there: bring the part to where it can be seen.
                    self._pick_part(part_id)
                    self._put_back()
                    return self._inspect(part_id, moved=True)
            else:
                self._move_above(tip[0], tip[1])
                self._move_straight(tip)
            image = self._photograph(part, top)
        if not shows_part(image, part.color):
            self._tracker.lose(part)
            self._home()  # so that the next look shows where it went
            raise _Failed("not_seen", message="the part has moved; look again", part=part_id)
        self.close_up = image
        try:
            # An AI takes real time, during which the cell keeps moving. The simple check does
            # not, so that runs with it are repeatable.
            verdict = (self.while_running(lambda: self.inspector(image))
                       if getattr(self.inspector, "slow", False) else self.inspector(image))
        except InspectionError as error:
            raise _Failed("inspection_failed", message=str(error), part=part_id) from error
        return {"part": part_id, "color": part.color, "shape": part.shape, **asdict(verdict)}

    def _photograph(self, part: SeenPart, top: float) -> np.ndarray:
        image = self.cell.render("wrist", *CLOSE_UP_SIZE)
        camera = Camera(*self.cell.camera_calibration("wrist"), CLOSE_UP_SIZE)
        return crop_close_up(image, camera, (*part.position_at(self.cell.time), top))

    def _photograph_moving(self, part: SeenPart, top: float) -> np.ndarray:
        """Fly along with a part on the belt, and take the picture at belt speed."""
        def arrival(y: float) -> float:
            return part.seen_at + (y - part.y) / part.speed

        ride, move = self._plan_catch(
            part.x, part.speed, arrival, contact_z=INSPECT_HEIGHT, hover_z=INSPECT_HEIGHT + 0.03,
            aim=lambda x, y: self._aim_wrist_camera(x, y, top)[:2],
        )
        self._follow(move)
        assert ride.part_y is not None  # a catch always knows where it meets the part
        taken_at = arrival(ride.part_y)
        self._wait(taken_at - ride.DESCENT - self.cell.time)
        motion = ride.trajectory(self._kinematics, self._qpos)
        if motion is None:
            raise _Failed("unreachable", message="the arm cannot follow the part")
        images: list[np.ndarray] = []

        def shoot() -> None:
            if not images and self.cell.time >= taken_at + ride.DWELL / 2:
                images.append(self._photograph(part, top))

        self._follow(motion, each=shoot)
        return images[0]

    def _aim_wrist_camera(self, x: float, y: float, top: float) -> np.ndarray:
        """Where the cup tip must be for the wrist camera to look straight at a point."""
        tip = np.array([x, y, INSPECT_HEIGHT])
        for _ in range(4):
            solution = self._kinematics.inverse(tip)
            if not solution.ok:
                raise _Failed("unreachable", message="the camera cannot see that point", x=x, y=y)
            eye, view = self._kinematics.camera_pose("wrist", solution.qpos)
            seen = eye + view * (top - eye[2]) / view[2]
            tip[:2] += np.array([x, y]) - seen[:2]
        return tip

    def _pick_part(self, part_id: str) -> dict:
        part = self._known(part_id)
        self._target = part_id
        try:
            if part.speed:
                details = self._catch(part.x, part.y, part.speed, part.seen_at, part)
            else:
                details = self._pick(part.x, part.y, part)
        except _Failed as failure:
            if failure.result.error == "nothing_there":
                # It is not where it was.
                self._tracker.lose(replace(part, raised=0.0),
                                   np.inf if part.raised else self._tracker.NUDGE)
            elif failure.result.error == "dropped":
                self._lose_held(part)
            elif self.cell.attached and failure.result.error != "already_holding":
                self._tracker.forget(part_id)  # it is no longer a part that lies somewhere
                self._held = part
                failure.result.details["in_the_cup"] = True
            raise
        finally:
            self._target = None
        self._tracker.forget(part_id)
        self._held = part
        return {"part": part_id, "color": part.color, "shape": part.shape, **details}

    def _home(self) -> dict:
        self._rise()
        self._follow(Trajectory([self._qpos, HOME_QPOS]))
        return {}

    def _on_top(self, x: float, y: float, surface: float) -> tuple[float, float]:
        """Where a part really is that lies on another one. It is closer to the overhead camera
        than it was taken to be, so it only looks as if it were at (x, y)."""
        eye = self._camera.position
        nearer = (eye[2] - surface - PART_HEIGHT) / (eye[2] - surface)
        return (float(eye[0] + (x - eye[0]) * nearer), float(eye[1] + (y - eye[1]) * nearer))

    def _pick(self, x: float, y: float, part: SeenPart | None = None, layer: int = 0) -> dict:
        if self.cell.attached:
            raise _Failed("already_holding", message="place the held part first")
        if not np.isfinite([x, y]).all():
            raise _Failed("unreachable", message="the position is not a number", x=x, y=y)
        # It lies on another part, or on the wall of a bin.
        lift = layer * PART_HEIGHT + (part.raised if part else 0.0)
        folded = not self._reaches(x, y, LOWEST_PICK + lift)
        if folded:
            self._fold_over(x, y, LOWEST_PICK + lift)
        else:
            self._move_above(x, y)
        on_belt = (self.cell.belt_speed > 0
                   and self.shield.belt_x[0] <= x <= self.shield.belt_x[1])
        surface = (BELT_TOP if on_belt else 0.0) + PART_HEIGHT + lift
        higher = self._on_top(x, y, surface)
        seen: list[str] = []
        looked: list[str] = []

        def check() -> bool:  # on the way down, just before the cup blocks the view
            height = self._kinematics.forward(self._qpos)[0][2] - lift
            if part and not lift and not looked and height < CHECK_HEIGHT + PART_HEIGHT:
                looked.append(self._under_cup(*higher, surface + PART_HEIGHT, part))
                if looked == ["right"] and self._under_cup(x, y, surface, part) != "right":
                    seen.append("on_top")
            if part and not seen and height < CHECK_HEIGHT:
                seen.append(self._under_cup(x, y, surface, part))
            return "on_top" in seen  # stop before the cup pushes against it

        try:
            self._move_straight((x, y, APPROACH_HEIGHT + lift), until=check)
        except _Failed as failure:
            if folded or failure.result.error != "unreachable":
                raise
            self._fold_over(x, y, LOWEST_PICK + lift)  # it was a close call
            self._move_straight((x, y, APPROACH_HEIGHT + lift), until=check)
        if part and seen == ["on_top"]:
            self._rise()
            return self._pick(*higher, part, layer=1)
        # Come to rest right at the top of the part, so that touching it is gentle. If
        # nothing is there, feel for it slowly a little further down.
        if part and seen not in ([], ["right"]):
            self._rise()
            self._refuse(part, seen[0])
        top = surface - PRESS
        height = APPROACH_HEIGHT + lift
        for target, speed in ((top, APPROACH_SPEED), (LOWEST_PICK + lift, SEARCH_SPEED)):
            if not self.cell.attached:
                self._move_straight((x, y, target), min_duration=(height - target) / speed,
                                    until=self.cell.suction_on)
            height = target
        found = self.cell.attached
        self._rise()
        if not found:
            raise _Failed("nothing_there", message="the cup touched no part", x=x, y=y)
        if not self.cell.attached:
            self._wait(0.6)  # until it has landed, or its shape is easily misread
            raise _Failed("dropped", message="the part came off while lifting", x=x, y=y)
        return {"x": x, "y": y}

    def _under_cup(self, x: float, y: float, top: float, part: SeenPart) -> str:
        """What the wrist camera sees just where the cup will touch: the "right" part, the
        "other_shape", or something else, "not_there".

        Off-center, the cup could touch a neighbor first.
        """
        image = self.cell.render("wrist", *CLOSE_UP_SIZE)
        camera = Camera(*self.cell.camera_calibration("wrist"), CLOSE_UP_SIZE)
        angles = np.linspace(0, 2 * np.pi, 24, endpoint=False)
        ring = np.column_stack([x + 0.015 * np.cos(angles), y + 0.015 * np.sin(angles),
                                np.full(24, top)])
        if color_share(image, camera.to_pixels(ring), part.color) <= CENTERED:
            return "not_there"
        cube = looks_like_a_cube(image, camera, x, y, top, part.color)
        return "right" if (cube if part.shape == "cube" else -cube) > -SHAPE_CLEAR else (
            "other_shape")

    def _refuse(self, part: SeenPart, seen: str) -> NoReturn:
        """Say why this part was not touched, after looking at it from close by."""
        if seen == "other_shape":
            self._tracker.correct_shape(part)
            raise _Failed("other_shape", message=f"from close by it is not a {part.shape}; "
                          "look again", part=part.id)
        # For example, a queue on the belt can move while the arm is on its way.
        raise _Failed("nothing_there", message=f"the {part.color} part is not right under the "
                      "cup; look again", part=part.id)

    def _catch(self, x: float, y: float, speed: float, seen_at: float | None,
               part: SeenPart | None = None) -> dict:
        if self.cell.attached:
            raise _Failed("already_holding", message="place the held part first")
        seen_at = self.cell.time if seen_at is None else seen_at
        if not np.isfinite([x, y, speed, seen_at]).all() or speed < 0:
            raise _Failed("unreachable", message="position, speed and time must be valid numbers")
        if not self.shield.belt_x[0] <= x <= self.shield.belt_x[1]:
            raise _Failed("not_on_belt", message="only parts on the belt move", x=x, y=y)
        self._rise()

        def arrival(contact_y: float) -> float:  # when the part gets there
            return seen_at + (contact_y - y) / speed

        catch, move = self._plan_catch(
            x, speed, arrival, contact_z=BELT_TOP + PART_HEIGHT - PRESS, hover_z=CATCH_HOVER)
        self._follow(move)
        self._wait(arrival(catch.contact_y) - catch.DESCENT - self.cell.time)
        motion = catch.trajectory(self._kinematics, self._qpos)
        if motion is None:
            raise _Failed("unreachable", message="the arm cannot follow the part", x=x, y=y)
        # Checked as if already holding the part, which is the stricter case.
        seen: list[str] = []

        def not_there() -> bool:  # on the way down, just before the cup blocks the view
            if part and not seen and self._kinematics.forward(self._qpos)[0][2] < CHECK_HEIGHT:
                here = y + speed * (self.cell.time - seen_at)
                seen.append(self._under_cup(x, here, BELT_TOP + PART_HEIGHT, part))
            return seen not in ([], ["right"])

        self._follow(motion, until=not_there, each=self.cell.suction_on, load=PART_HEIGHT)
        self._rise()
        if part and seen not in ([], ["right"]):
            self._refuse(part, seen[0])
        if not self.cell.attached:
            raise _Failed("nothing_there", message="the cup touched no part",
                          x=x, y=round(catch.contact_y, 3))
        return {"x": x, "y": round(catch.contact_y, 3)}

    def _plan_catch(
        self, x: float, speed: float, arrival: Callable[[float], float], contact_z: float,
        hover_z: float, aim: Callable[[float, float], Numbers] = lambda x, y: (x, y)
    ) -> tuple[BeltCatch, Trajectory]:
        """The earliest meeting point that the arm can get to before the part.

        `aim` gives where the cup must be when the part is at (x, y).
        """
        waiting = [p.y for p in self._tracker.parts.values() if p.on_belt and not p.speed]
        last_y = min([CATCH_Y[1], *(y - 0.06 for y in waiting)])  # it stops behind those
        for part_y in np.arange(CATCH_Y[0], last_y, 0.02):
            if arrival(part_y) - BeltCatch.DESCENT - self.cell.time < 0.15:
                continue
            tip_x, tip_y = aim(x, float(part_y))
            catch = BeltCatch(
                float(tip_x), float(tip_y), speed, contact_z=contact_z,
                hover_z=hover_z, lift_z=TRAVEL_HEIGHT, part_y=float(part_y),
            )
            spare = arrival(part_y) - catch.DESCENT - self.cell.time - 0.15
            ends = catch.tip(np.array([0.0, catch.duration]))[:, 1]
            if spare <= 0 or ends[0] < CATCH_Y[0] or ends[1] > CATCH_Y[1]:
                continue
            hover = self._kinematics.inverse(catch.hover)
            if hover.ok:
                move = Trajectory([self._qpos, hover.qpos])
                if move.duration <= spare:
                    return catch, move
        raise _Failed("too_late", message="the part passes before the arm can meet it; "
                      "pick it at the end of the belt, or take the next one")

    def _place(self, bin_name: str) -> dict:
        if bin_name not in BINS:
            raise _Failed("unknown_bin", bin=bin_name, choices=list(BINS))
        if not self.cell.attached:
            if self._held:  # it came off while the arm was waiting
                return self._came_off(bin_name)
            raise _Failed("not_holding", message="pick a part first")
        before = self.cell.bin_count(bin_name)
        # Fill the bin in layers of four, so that parts do not pile up in the middle.
        layer, slot = divmod(before, 4)
        cx, cy = BINS[bin_name].center
        x = cx + (0.035 if slot in (1, 2) else -0.035)
        y = cy + (0.035 if slot >= 2 else -0.035)

        def came_off() -> bool:
            return not self.cell.attached

        self._carry_above(x, y, bin_name, until=came_off)
        if self.cell.attached:
            image = self.cell.render("wrist", *CLOSE_UP_SIZE)
            camera = Camera(*self.cell.camera_calibration("wrist"), CLOSE_UP_SIZE)
            if lid_closed(image, camera, BINS[bin_name].center):
                raise _Failed("bin_blocked", bin=bin_name, message="the bin's lid is closed; the "
                              "part is still in the cup. Wait a little, then place it again")
            self._move_straight((x, y, (layer + 1) * PART_HEIGHT + 0.025), until=came_off)
        if not self.cell.attached:
            return self._came_off(bin_name)
        held, self._held = self._held, None
        self.cell.suction_off()
        self._wait(0.3)
        self._rise()
        self._wait(0.2)
        if self.cell.bin_count(bin_name) <= before:
            self._lose_held(held)
            raise _Failed("missed_bin", message="the part is not in the bin", bin=bin_name)
        self._counts[bin_name] = self.cell.bin_count(bin_name)
        return {"bin": bin_name, "parts_in_bin": self.cell.bin_count(bin_name)}

    def _came_off(self, bin_name: str) -> dict:
        """Find out where a part fell that was on its way to a bin."""
        held, self._held = self._held, None
        self._wait(0.6)  # until it has landed
        into = next((n for n in BINS if self.cell.bin_count(n) > self._counts[n]), None)
        if into:
            self._counts[into] += 1
        self._rise()
        if into == bin_name:
            return {"bin": bin_name, "parts_in_bin": self.cell.bin_count(bin_name),
                    "came_off": True}
        if into:
            raise _Failed("wrong_bin", bin=bin_name, fell_into=into, message="the part came "
                          f"off on the way and fell into {into}, where it cannot be picked")
        self._lose_held(held)
        raise _Failed("dropped", message="the part came off on the way", bin=bin_name)

    def _put_back(self) -> dict:
        if not self.cell.attached:
            raise _Failed("not_holding", message="there is no part to put down")
        self._home()  # with the part, so that the arm hides nothing on the table
        self._look()
        x, y = self._free_spot()
        self._move_above(x, y)
        self._move_straight((x, y, PART_HEIGHT + 0.006))
        held, self._held = self._held, None
        if not self.cell.attached:
            self._lose_held(held)
            raise _Failed("dropped", message="the part came off on the way")
        self.cell.suction_off()
        self._wait(0.3)
        self._rise()
        if held:  # it is known where it is now, so it keeps its id
            self._tracker.parts[held.id] = replace(
                held, x=x, y=y, on_belt=False, speed=0.0, seen_at=self.cell.time)
        return {"x": round(x, 3), "y": round(y, 3)}

    def _free_spot(self) -> tuple[float, float]:
        """The place on the table that is furthest from every part."""
        parts = [p.position_at(self.cell.time) for p in self._tracker.parts.values()]
        spots = [(float(x), float(y)) for x in np.linspace(*PARTS_X, 5)
                 for y in np.linspace(*PARTS_Y, 9)]

        def room(spot: Numbers) -> float:
            return min((np.hypot(spot[0] - x, spot[1] - y) for x, y in parts), default=1.0)

        best = max(spots, key=room)
        if room(best) < MIN_PART_SPACING:
            raise _Failed("no_room", message="there is no free spot on the table")
        return best

    def _lose_held(self, held: SeenPart | None) -> None:
        if held:
            tip, _ = self._kinematics.forward(self._qpos)
            self._tracker.lose(replace(held, x=float(tip[0]), y=float(tip[1]), speed=0.0,
                                       seen_at=self.cell.time), within=np.inf)

    # --- motion ---------------------------------------------------------------------

    @property
    def _qpos(self) -> np.ndarray:
        return self.cell.joint_positions()

    def _move_above(self, x: float, y: float,
                    until: Callable[[], bool] | None = None) -> None:
        """Rise, then cross the table at travel height."""
        target = self._kinematics.inverse((x, y, TRAVEL_HEIGHT))
        if not target.ok:
            raise _Failed("unreachable", message="the arm cannot reach that point", x=x, y=y)
        self._rise()
        swing = Trajectory([self._qpos, target.qpos])
        problem = self._problem(swing)
        if problem:
            # The quickest way swings too wide, as from the far end of the belt to a bin.
            path = self._kinematics.straight_path(self._qpos, (x, y, TRAVEL_HEIGHT))
            if path is None:
                raise _Failed("unsafe", message=problem)
            swing = Trajectory(path)
        self._follow(swing, until)

    def _reaches(self, x: float, y: float, z: float) -> bool:
        """Whether the arm gets from above a point straight down to it in its usual posture."""
        above = self._kinematics.inverse((x, y, TRAVEL_HEIGHT))
        return above.ok and self._kinematics.straight_path(above.qpos, (x, y, z)) is not None

    def _fold_over(self, x: float, y: float, z: float, look_at: float | None = None) -> None:
        """Move above a point close to the robot's base, in a posture that gets down to z there.
        With `look_at`, go down too, to where the wrist camera sees the point at that height."""
        self._rise()

        def allowed(motion: Trajectory, load: float = PART_HEIGHT) -> bool:
            return self.shield.check(motion, self._kinematics, motion.qpos(0.0), load,
                                     self._loose) is None

        for above in self._kinematics.postures((x, y, TRAVEL_HEIGHT), self._qpos):
            down = self._kinematics.straight_path(above, (x, y, z))
            for _ in range(4 if look_at is not None else 0):
                if down is None:
                    break
                eye, view = self._kinematics.camera_pose("wrist", down[-1])
                seen = eye + view * (look_at - eye[2]) / view[2]
                tip = self._kinematics.forward(down[-1])[0][:2] + (x, y) - seen[:2]
                over = self._kinematics.inverse((*tip, TRAVEL_HEIGHT), start=down[0])
                down = (self._kinematics.straight_path(over.qpos, (*tip, z)) if over.ok else None)
            if down is None or not allowed(Trajectory(down), load=0.0):
                continue
            ways = [[Trajectory([self._qpos, down[0]])]]
            for reach in FROM_FURTHER_OUT:  # around the base, then straight in
                out = self._kinematics.forward(down[0])[0] * (reach, reach, 1.0)
                path = self._kinematics.straight_path(down[0], out)
                if path is not None:
                    ways.append([Trajectory([self._qpos, path[-1]]), Trajectory(path[::-1])])
            for swings in ways:
                if all(map(allowed, swings)):  # as if with a part, as it may be on the way back
                    back = [Trajectory(m.waypoints[::-1]) for m in reversed(swings)]
                    self._way_back, self._way_down = back, list(down)
                    for swing in swings:
                        self._follow(swing)
                    if look_at is not None:
                        self._follow(Trajectory(down))
                    return
        raise _Failed("unreachable", message="the arm cannot get down to that point", x=x, y=y)

    def _carry_above(self, x: float, y: float, bin_name: str, until: Callable[[], bool]) -> None:
        """Bring a part above a bin by the quickest way on which it cannot fall into another."""
        self._rise()
        start = self._qpos

        def motions(points: list) -> list[Trajectory]:
            stops = [start]
            for point in points:
                there = self._kinematics.inverse((*point, TRAVEL_HEIGHT), start=stops[-1])
                if not there.ok:
                    return []
                stops.append(there.qpos)
            if len(stops) == 2:
                return [Trajectory(stops)]
            return [Trajectory(stops[:-1]), Trajectory(stops[-2:])]  # with a rest at the entry

        cx, cy = BINS[bin_name].center
        ways = [motions([(x, y)])] + [
            motions([*detour, (cx + dx, cy + dy), (x, y)])
            for detour, (dx, dy) in itertools.product(DETOURS, ENTRIES)]
        for way in sorted(filter(None, ways), key=lambda way: sum(m.duration for m in way)):
            if any(self._could_fall_into_another(m, bin_name)
                   or self.shield.check(m, self._kinematics, m.qpos(0.0), PART_HEIGHT,
                                        self._loose)
                   for m in way):
                continue
            for motion in way:
                self._follow(motion, until)
                if until():
                    return
            return
        self._move_above(x, y, until)  # a short risk is better than not placing it at all

    def _could_fall_into_another(self, motion: Trajectory, bin_name: str) -> bool:
        """Whether a part that comes off during this motion could land in a different bin."""
        times = np.linspace(0.0, motion.duration, 50)
        tips = np.array([self._kinematics.forward(motion.qpos(t))[0][:2] for t in times])
        speed = np.gradient(tips, times, axis=0)
        landing = np.concatenate([tips + speed * fall for fall in (0.0, FALL_TIME / 2, FALL_TIME)])
        return any((np.abs(landing - other.center).max(axis=1) < BIN_HALF_WIDTH + HELD_RADIUS)
                   .any() for name, other in BINS.items() if name != bin_name)

    def _problem(self, trajectory: Trajectory, load: float | None = None) -> str | None:
        """What the safety shield has against a motion, if anything."""
        if load is None:
            load = PART_HEIGHT if self.cell.attached else 0.0
        return self.shield.check(trajectory, self._kinematics, self._qpos, load, self._loose)

    def _loose(self, after: float) -> np.ndarray:
        """Where the parts should be some seconds from now, except the one to pick up."""
        moment = self.cell.time + after
        found = []
        waiting: list[tuple[float, float]] = []  # on the belt, further along
        for p in sorted(self._tracker.parts.values(), reverse=True,
                        key=lambda p: p.position_at(self.cell.time)[1]):
            x, y = p.position_at(moment)
            if p.speed:  # it stops behind the parts in its way
                now = p.position_at(self.cell.time)[1]
                y = max(now, min([y, *(there - 2 * CUBE_HALF_WIDTH for at, there in waiting
                                       if abs(at - x) < 2 * CUBE_HALF_WIDTH)]))
            if p.on_belt:
                waiting.append((x, y))
            if p.id != self._target:
                found.append((x, y, (BELT_TOP if p.on_belt else p.raised) + PART_HALF_HEIGHT))
        return np.array(found).reshape(-1, 3)

    def _rise(self) -> None:
        tip, _ = self._kinematics.forward(self._qpos)
        if tip[2] < TRAVEL_HEIGHT - 0.01:
            try:
                self._move_straight((tip[0], tip[1], TRAVEL_HEIGHT))
            except _Failed:
                up = [q for q in self._way_down[::-1]  # so go up the way it came down
                      if self._kinematics.forward(q)[0][2] > tip[2] + 0.005]
                if not up:
                    raise
                self._follow(Trajectory([self._qpos, *up]))
        self._way_down = []
        way_back, self._way_back = self._way_back, []
        for motion in way_back:  # to the usual posture, which other motions are planned from
            swing = Trajectory([self._qpos, *motion.waypoints[1:]])
            if self._problem(swing):  # it was stopped somewhere on the way
                swing = Trajectory([self._qpos, HOME_QPOS])
            self._follow(swing)

    def _move_straight(self, position: Numbers, min_duration: float = 0.0,
                       until: Callable[[], bool] | None = None) -> None:
        path = self._kinematics.straight_path(self._qpos, position)
        if path is None:
            raise _Failed("unreachable", message="no straight path to that point",
                          position=[round(float(v), 3) for v in position])
        self._follow(Trajectory(path, min_duration), until)

    def _follow(
        self, trajectory: Trajectory, until: Callable[[], bool] | None = None,
        each: Callable[[], object] | None = None, load: float | None = None,
    ) -> None:
        """Check a motion with the safety shield, then do it. The only code that moves the arm.

        Eases to a stop early once `until` returns True. `each` is called after every control
        update.
        """
        problem = self._problem(trajectory, load)
        if problem and LOOSE_PART in problem:
            raise _Failed("part_in_the_way", message=f"{problem}; look again")
        if problem:
            raise _Failed("unsafe", message=problem)
        steps = int(np.ceil(trajectory.duration / self.cell.control_period))
        for i in range(1, steps + 1):
            moment = trajectory.duration * i / steps
            # Leading by the servo's lag keeps the arm on the planned path.
            self.cell.command_joints(
                trajectory.qpos(moment) + SERVO_LAG * trajectory.qvel(moment))
            self._motion = trajectory, moment
            self._tick()
            if self.should_stop():
                self._ease_off(trajectory, moment)
                raise Stopped
            if each is not None:
                each()
            if until is not None and until():
                self._ease_off(trajectory, moment)
                break
        self._motion = None
        self._wait(0.06)

    def _ease_off(self, trajectory: Trajectory, moment: float) -> None:
        """Slow down along the same (already checked) path until at rest."""
        self._motion = None
        dt = self.cell.control_period
        needed = np.abs(trajectory.qvel(moment)) / (BRAKING * MAX_JOINT_ACCELERATION)
        steps = int(np.ceil(max(STOP_TIME, needed.max()) / dt))
        for i in range(1, steps + 1):
            rate = 1 - i / steps
            moment = min(moment + rate * dt, trajectory.duration)
            self.cell.command_joints(
                trajectory.qpos(moment) + SERVO_LAG * rate * trajectory.qvel(moment))
            self._tick()

    def _wait(self, seconds: float) -> None:
        for _ in range(round(seconds / self.cell.control_period)):
            if self.should_stop():
                raise Stopped
            self._tick()

    def _tick(self) -> None:
        self.cell.tick()
        if self.on_step is not None:
            self.on_step()
