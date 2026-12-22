"""Robot skills the agent can call: look, inspect, pick, place, home, report (TASKS.md 1.4).

So far: home, pick and place, on the table and on the moving belt. Skills take coordinates
and use only what a real robot could sense: its joints, the cup's vacuum, and a part counter
in each bin.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from workcell.kinematics import N_JOINTS, BeltCatch, Kinematics, Trajectory
from workcell.safety import Shield
from workcell.scene import BELT_TOP, BINS, HOME_QPOS, PART_HALF_HEIGHT, Workcell

TRAVEL_HEIGHT = 0.22  # cup tip height when moving across the table
APPROACH_HEIGHT = 0.07  # where the slow final approach to a part begins
LOWEST_PICK = 0.028  # lower than any part's top: reaching it means nothing is there
APPROACH_SPEED = 0.06  # m/s, on average
SEARCH_SPEED = 0.015  # m/s, when no part was where its top should be
PRESS = 0.001  # aim slightly below the part's top, to be sure of touching it
STOP_TIME = 0.06  # seconds to ease to a stop after touching something
PART_HEIGHT = 2 * PART_HALF_HEIGHT
CATCH_Y = (-0.34, 0.34)  # the stretch of belt where moving parts are caught
CATCH_HOVER = 0.16  # cup tip height while waiting for a moving part
CONTROL_STEPS = 2  # physics steps per control update
SERVO_LAG = 0.1  # seconds; the arm's damping gain divided by its stiffness gain


@dataclass(frozen=True)
class SkillResult:
    ok: bool
    error: str | None = None  # a short code, for the agent to act on
    details: dict = field(default_factory=dict)


class _Failed(Exception):
    def __init__(self, error: str, **details):
        super().__init__(error)
        self.result = SkillResult(False, error, details)


class Robot:
    """The arm, controlled through skills. Each skill runs until it finishes or fails.

    `on_step` is called after every control update, for example to record video.
    """

    def __init__(
        self, cell: Workcell, shield: Shield = Shield(),
        on_step: Callable[[], None] | None = None,
    ):
        self.cell = cell
        self.shield = shield
        self.on_step = on_step
        self._kinematics = Kinematics(cell.model)

    # --- skills ---------------------------------------------------------------------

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
        if speed:
            return self._run(self._catch, x, y, speed, seen_at)
        return self._run(self._pick, x, y)

    def place(self, bin_name: str) -> SkillResult:
        """Put the held part into a bin: "A", "B" or "reject"."""
        return self._run(self._place, bin_name)

    def wait(self, seconds: float) -> None:
        """Hold still while the simulation runs."""
        self._wait(seconds)

    def _run(self, skill, *args) -> SkillResult:
        if self._kinematics.model is not self.cell.model:  # the scene was reset
            self._kinematics = Kinematics(self.cell.model)
        started = self.cell.time
        try:
            details = skill(*args)
        except _Failed as failure:
            return failure.result
        return SkillResult(True, None, {**details, "seconds": round(self.cell.time - started, 2)})

    def _home(self) -> dict:
        self._rise()
        self._follow(Trajectory([self._qpos, HOME_QPOS]))
        return {}

    def _pick(self, x: float, y: float) -> dict:
        if self.cell.attached:
            raise _Failed("already_holding", message="place the held part first")
        if not np.isfinite([x, y]).all():
            raise _Failed("unreachable", message="the position is not a number", x=x, y=y)
        self._move_above(x, y)
        self._move_straight((x, y, APPROACH_HEIGHT))
        # Come to rest right at the top of the part, so that touching it is gentle. If
        # nothing is there, feel for it slowly a little further down.
        on_belt = (self.cell.belt_speed > 0
                   and self.shield.belt_x[0] <= x <= self.shield.belt_x[1])
        top = (BELT_TOP if on_belt else 0.0) + PART_HEIGHT - PRESS
        height = APPROACH_HEIGHT
        for target, speed in ((top, APPROACH_SPEED), (LOWEST_PICK, SEARCH_SPEED)):
            if not self.cell.attached:
                self._move_straight((x, y, target), min_duration=(height - target) / speed,
                                    until=self.cell.suction_on)
            height = target
        found = self.cell.attached
        self._rise()
        if not found:
            raise _Failed("nothing_there", message="the cup touched no part", x=x, y=y)
        if not self.cell.attached:
            raise _Failed("dropped", message="the part came off while lifting", x=x, y=y)
        return {"x": x, "y": y}

    def _catch(self, x: float, y: float, speed: float, seen_at: float | None) -> dict:
        if self.cell.attached:
            raise _Failed("already_holding", message="place the held part first")
        seen_at = self.cell.time if seen_at is None else seen_at
        if not np.isfinite([x, y, speed, seen_at]).all() or speed < 0:
            raise _Failed("unreachable", message="position, speed and time must be valid numbers")
        if not self.shield.belt_x[0] <= x <= self.shield.belt_x[1]:
            raise _Failed("not_on_belt", message="only parts on the belt move", x=x, y=y)
        self._rise()

        def arrival(contact_y):  # when the part gets there
            return seen_at + (contact_y - y) / speed

        catch, move = self._plan_catch(x, speed, arrival)
        self._follow(move)
        self._wait(arrival(catch.contact_y) - catch.DESCENT - self.cell.time)
        motion = catch.trajectory(self._kinematics, self._qpos)
        if motion is None:
            raise _Failed("unreachable", message="the arm cannot follow the part", x=x, y=y)
        # Checked as if already holding the part, which is the stricter case.
        self._follow(motion, each=self.cell.suction_on, load=PART_HEIGHT)
        self._rise()
        if not self.cell.attached:
            raise _Failed("nothing_there", message="the cup touched no part",
                          x=x, y=round(catch.contact_y, 3))
        return {"x": x, "y": round(catch.contact_y, 3)}

    def _plan_catch(self, x, speed, arrival) -> tuple[BeltCatch, Trajectory]:
        """The earliest meeting point that the arm can get to before the part."""
        for contact_y in np.arange(CATCH_Y[0], CATCH_Y[1], 0.02):
            catch = BeltCatch(
                x, float(contact_y), speed, contact_z=BELT_TOP + PART_HEIGHT - PRESS,
                hover_z=CATCH_HOVER, lift_z=TRAVEL_HEIGHT,
            )
            spare = arrival(contact_y) - catch.DESCENT - self.cell.time - 0.15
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
            raise _Failed("not_holding", message="pick a part first")
        before = self.cell.bin_count(bin_name)
        # Fill the bin in layers of four, so that parts do not pile up in the middle.
        layer, slot = divmod(before, 4)
        cx, cy = BINS[bin_name].center
        x = cx + (0.035 if slot in (1, 2) else -0.035)
        y = cy + (0.035 if slot >= 2 else -0.035)
        self._move_above(x, y)
        self._move_straight((x, y, (layer + 1) * PART_HEIGHT + 0.025))
        if not self.cell.attached:
            raise _Failed("dropped", message="the part came off on the way", bin=bin_name)
        self.cell.suction_off()
        self._wait(0.3)
        self._rise()
        self._wait(0.2)
        if self.cell.bin_count(bin_name) <= before:
            raise _Failed("missed_bin", message="the part is not in the bin", bin=bin_name)
        return {"bin": bin_name, "parts_in_bin": self.cell.bin_count(bin_name)}

    # --- motion ---------------------------------------------------------------------

    @property
    def _qpos(self) -> np.ndarray:
        return self.cell.data.qpos[:N_JOINTS].copy()

    def _move_above(self, x: float, y: float) -> None:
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
        self._follow(swing)

    def _problem(self, trajectory: Trajectory, load: float | None = None) -> str | None:
        """What the safety shield has against a motion, if anything."""
        if load is None:
            load = PART_HEIGHT if self.cell.attached else 0.0
        return self.shield.check(trajectory, self._kinematics, self._qpos, load)

    def _rise(self) -> None:
        tip, _ = self._kinematics.forward(self._qpos)
        if tip[2] < TRAVEL_HEIGHT - 0.01:
            self._move_straight((tip[0], tip[1], TRAVEL_HEIGHT))

    def _move_straight(self, position, min_duration: float = 0.0, until=None) -> None:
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

        Eases to a stop early once `until` returns True. `each` is called after every control update.
        """
        problem = self._problem(trajectory, load)
        if problem:
            raise _Failed("unsafe", message=problem)
        ctrl = self.cell.data.ctrl
        steps = int(np.ceil(trajectory.duration / (CONTROL_STEPS * self.cell.model.opt.timestep)))
        for i in range(1, steps + 1):
            time = trajectory.duration * i / steps
            # Leading by the servo's lag keeps the arm on the planned path.
            ctrl[:N_JOINTS] = trajectory.qpos(time) + SERVO_LAG * trajectory.qvel(time)
            self._tick()
            if each is not None:
                each()
            if until is not None and until():
                self._ease_off(trajectory, time)
                break
        self._wait(0.06)

    def _ease_off(self, trajectory: Trajectory, time: float) -> None:
        """Slow down along the same (already checked) path until at rest."""
        dt = CONTROL_STEPS * self.cell.model.opt.timestep
        steps = round(STOP_TIME / dt)
        for i in range(1, steps + 1):
            rate = 1 - i / steps
            time = min(time + rate * dt, trajectory.duration)
            self.cell.data.ctrl[:N_JOINTS] = (
                trajectory.qpos(time) + SERVO_LAG * rate * trajectory.qvel(time)
            )
            self._tick()

    def _wait(self, seconds: float) -> None:
        for _ in range(round(seconds / (CONTROL_STEPS * self.cell.model.opt.timestep))):
            self._tick()

    def _tick(self) -> None:
        self.cell.step(CONTROL_STEPS)
        if self.on_step is not None:
            self.on_step()
