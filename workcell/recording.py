"""Saves how everything moved during a job, so that it can be watched again from any angle.

Keeps the joint positions 15 times a second. The scene itself is made again from its seed.
Only for people: a replay contains true positions, which the robot never gets to see.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from workcell.chaos import FAULTS, ChaoticWorkcell
from workcell.scene import Workcell

PERIOD = 1 / 15
JUMP = 0.1  # meters: a part that moves further between two moments has just arrived


@dataclass(frozen=True)
class SceneSettings:
    """What a scene is made from. The same settings always give the same scene."""

    seed: int = 3
    n_parts: int = 8
    belt: bool = True
    belt_speed: float = 0.05
    spawn_interval: float = 15.0
    chaos: float = 0.0  # the chance of each kind of fault at every pick (chaos.py)
    fault: str = "all"  # or only this kind
    astray: bool = False  # one part lies in the operator area, where the arm may not go

    def build(self) -> Workcell:
        """Make the scene."""
        cell = self._build()
        if self.astray and cell.truth_parts:
            cell.leave_in_operator_area(next(iter(cell.truth_parts)))
        return cell

    def _build(self) -> Workcell:
        if self.chaos:
            kinds = FAULTS if self.fault == "all" else (self.fault,)
            return ChaoticWorkcell(self.seed, self.n_parts, self.belt,
                                   chaos=dict.fromkeys(kinds, self.chaos),
                                   belt_speed=self.belt_speed, spawn_interval=self.spawn_interval)
        return Workcell(self.seed, self.n_parts, self.belt, belt_speed=self.belt_speed,
                        spawn_interval=self.spawn_interval)


class Recorder:
    """Saves a job while it runs: its settings, and the arm and parts over time."""

    def __init__(self, folder: Path, settings: SceneSettings):
        self._folder = folder
        self._settings = settings
        self._times: list[float] = []
        self._joints: list[np.ndarray] = []
        self._lids: list[np.ndarray] = []  # and the belt's slats

    def add(self, cell: Workcell) -> None:
        """Call this after every control update. Keeps only as much as needed."""
        if not self._times or cell.time - self._times[-1] >= PERIOD - 1e-6:
            self._keep(cell)

    def _keep(self, cell: Workcell) -> None:
        self._times.append(cell.time)
        self._joints.append(cell.data.qpos.astype(np.float32))
        self._lids.append(cell.data.mocap_pos.astype(np.float32))

    def save(self, cell: Workcell) -> None:
        """Write everything up to now. Can be called again when more has happened."""
        if self._times:
            if cell.time > self._times[-1]:
                self._keep(cell)
            self._folder.mkdir(parents=True, exist_ok=True)
            (self._folder / "scene.json").write_text(json.dumps(asdict(self._settings)))
            np.savez_compressed(self._folder / "motion.npz", times=np.array(self._times),
                                joints=np.array(self._joints), lids=np.array(self._lids))


class Recording:
    """A saved job's motion."""

    def __init__(self, folder: Path):
        self.settings = SceneSettings(**json.loads((folder / "scene.json").read_text()))
        with np.load(folder / "motion.npz") as saved:
            self.times, self.joints = saved["times"], saved["joints"].astype(float)
            self._lids = saved["lids"] if "lids" in saved else None  # not in older jobs

    def lids_at(self, time: float) -> np.ndarray | None:
        """Which bins had their lid closed at a time."""
        if self._lids is None:
            return None
        return self._lids[max(int(np.searchsorted(self.times, time, "right")) - 1, 0)]

    def at(self, time: float) -> np.ndarray:
        """The joint positions at a moment, in between two saved ones if need be."""
        after = int(np.clip(np.searchsorted(self.times, time), 1, len(self.times) - 1))
        if len(self.times) == 1:
            return self.joints[0]
        before = after - 1
        a, b = self.joints[before], self.joints[after]
        span = self.times[after] - self.times[before]
        share = float(np.clip((time - self.times[before]) / span, 0, 1))
        return np.where(np.abs(b - a) > JUMP, a if share < 1 else b, a + share * (b - a))
