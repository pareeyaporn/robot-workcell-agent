"""Chaos mode: a simulated cell in which things go wrong on purpose (TASKS.md 3.2).

Every time the cup takes hold of a part, each kind of fault may be set off, by chance and a few
seconds later. The robot is never told. It can only notice with its cameras and sensors, as in
a real cell. What went wrong goes to `faults`, for the log and for scoring.

    slip      the held part comes off the cup
    knocked   a part is knocked off the table and lies on the floor, out of reach
    blocked   a bin's lid closes for a while
    unclear   the overhead camera's picture is blurred or noisy for a while
    bumped    the overhead camera is pushed slightly out of place, and stays there
    belt      the belt changes speed, and keeps the new speed
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import cv2
import mujoco
import numpy as np

from workcell.layout import BIN_HALF_WIDTH, BINS, LID_HEIGHT
from workcell.scene import Workcell

FAULTS = ("slip", "knocked", "blocked", "unclear", "bumped", "belt")


class ChaoticWorkcell(Workcell):
    """`chaos` is the chance of each fault at every pick, or a chance for each kind."""

    def __init__(self, seed: int = 0, n_parts: int = 6, belt: bool = True,
                 chaos: float | dict[str, float] = 0.1, **kwargs: Any) -> None:
        self.chances = dict.fromkeys(FAULTS, chaos) if isinstance(chaos, (int, float)) else chaos
        if unknown := set(self.chances) - set(FAULTS):
            raise ValueError(f"unknown faults: {sorted(unknown)}")
        self.on_fault: Callable[[dict], object] | None = None
        super().__init__(seed, n_parts, belt, **kwargs)

    def reset(self, seed: int, *args: Any, **kwargs: Any) -> None:
        super().reset(seed, *args, **kwargs)
        self._chance = np.random.default_rng([seed, 4])
        self.faults: list[dict] = []
        self._due: list[tuple[float, str, str]] = []  # when, what, and which part was held
        self._reopen: dict[str, float] = {}
        self._unclear_until, self._blurred = 0.0, False
        self._calibration = super().camera_calibration("overhead")

    # --- when ------------------------------------------------------------------------

    def suction_on(self) -> bool:
        before = self._attached
        held = super().suction_on()
        if before is None and self._attached is not None:
            for kind in FAULTS:  # always as many random numbers, so that seeds stay comparable
                chance, delay = self._chance.random(2)
                if chance < self.chances.get(kind, 0.0):
                    longest = 3.0 if kind == "slip" else 8.0
                    self._due.append((self.time + 0.3 + delay * longest, kind, self._attached))
        return held

    def tick(self) -> None:
        super().tick()
        now = self.time
        for name in [n for n, until in self._reopen.items() if now >= until]:
            del self._reopen[name]
            self._lid(name).__setitem__(2, -0.35)
        for due in [d for d in self._due if now >= d[0]]:
            details = getattr(self, f"_{due[1]}")(due[2])
            if details is None:  # not possible right now
                if now < due[0] + 5 and due[1] != "slip":
                    continue
            else:
                fault = {"fault": due[1], "at": round(now, 2), **details}
                self.faults.append(fault)
                if self.on_fault:
                    self.on_fault(fault)
            self._due.remove(due)

    # --- what: each returns what happened, or None if it cannot happen now ------------

    def _slip(self, part: str) -> dict | None:
        if self._attached != part:
            return None
        self.suction_off()
        return {"part": part}

    def _knocked(self, _: Any) -> dict | None:
        on_table = [n for n in self.truth_parts if n != self._attached and n not in self._waiting
                    and self.truth_bin_of(n) is None and 0 < self.truth_position(n)[2] < 0.06]
        if not on_table:
            return None
        name = str(self._chance.choice(on_table))
        joint = self.data.joint(f"{name}_free")
        joint.qpos[:3] = [self._chance.uniform(0.2, 0.6), 0.80, -0.1]
        joint.qvel[:] = [0, 0.5, 0, 2, 0, 0]
        return {"part": name}

    def _blocked(self, _: Any) -> dict | None:
        cup = self.data.site("cup_tip").xpos
        far = [n for n, b in BINS.items() if n not in self._reopen
               and np.abs(cup[:2] - b.center).max() > BIN_HALF_WIDTH + 0.08]
        if not far:
            return None
        name, seconds = str(self._chance.choice(far)), float(self._chance.uniform(8, 20))
        self._lid(name)[2] = LID_HEIGHT
        self._reopen[name] = self.time + seconds
        return {"bin": name, "until": round(self.time + seconds, 2)}

    def _unclear(self, _: Any) -> dict:
        self._unclear_until = self.time + float(self._chance.uniform(2, 8))
        self._blurred = bool(self._chance.random() < 0.5)
        return {"how": "blurred" if self._blurred else "noisy",
                "until": round(self._unclear_until, 2)}

    def _bumped(self, _: Any) -> dict:
        camera = self.model.camera("overhead")
        shift = self._chance.uniform(-0.015, 0.015, 3)
        turn = np.radians(self._chance.uniform(-0.8, 0.8, 3))
        camera.pos[:] += shift
        change, turned = np.zeros(4), np.zeros(4)
        mujoco.mju_euler2Quat(change, turn, "xyz")
        mujoco.mju_mulQuat(turned, camera.quat, change)
        camera.quat[:] = turned
        return {"shift_mm": (1000 * shift).round(1).tolist(),
                "turn_degrees": np.degrees(turn).round(2).tolist()}

    def _belt(self, _: Any) -> dict | None:
        if not self.belt_speed:
            return None
        factor = float(self._chance.choice([0.5, 0.7, 1.4]))
        self.belt_speed = float(np.clip(self.belt_speed * factor, 0.02, 0.08))
        return {"speed": round(self.belt_speed, 3)}

    def _lid(self, name: str) -> np.ndarray:
        return self.data.mocap_pos[self.model.body(f"lid_{name}").mocapid[0]]

    # --- cameras ----------------------------------------------------------------------

    def render(self, camera: Any = "front", width: int = 640, height: int = 480) -> np.ndarray:
        image = super().render(camera, width, height)
        if isinstance(camera, str) and camera == "overhead" and self.time < self._unclear_until:
            if self._blurred:
                return cv2.GaussianBlur(image, (0, 0), 6 * height / 960)
            noise = np.random.default_rng(round(self.time * 1000)).normal(0, 45, image.shape)
            return np.clip(image + noise, 0, 255).astype(np.uint8)
        return image

    def camera_calibration(self, camera: str) -> tuple[np.ndarray, np.ndarray, float]:
        """What was measured when the cameras were set up. Nobody knows about a bump."""
        return self._calibration if camera == "overhead" else super().camera_calibration(camera)
