"""Runs a workcell in real time on a background thread, for the dashboard.

One thread owns the simulation and its renderer, because OpenGL contexts belong to a
thread. The dashboard only sends it settings and reads the latest snapshot.
"""

from __future__ import annotations

import io
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import mujoco
from PIL import Image

from workcell.scene import Workcell
from workcell.scripted import deliver
from workcell.skills import Robot

CAMERAS = ("front", "overhead", "wrist")
FPS = 15
FRAME_SIZE = (720, 540)
IDLE_AFTER = 3.0  # seconds without a viewer before the simulation waits


@dataclass(frozen=True)
class SceneSettings:
    seed: int = 3
    n_parts: int = 8
    belt: bool = True
    belt_speed: float = 0.05
    spawn_interval: float = 15.0


@dataclass(frozen=True)
class View:
    """A free camera orbiting the workcell. Angles in degrees, distance in meters."""

    azimuth: float = 140.0
    elevation: float = -28.0
    distance: float = 2.0

    def camera(self) -> mujoco.MjvCamera:
        camera = mujoco.MjvCamera()
        camera.type = mujoco.mjtCamera.mjCAMERA_FREE
        camera.lookat[:] = (0.32, 0.0, 0.15)
        camera.azimuth, camera.elevation = self.azimuth, self.elevation
        camera.distance = self.distance
        return camera


@dataclass(frozen=True)
class Snapshot:
    """The latest state, for display to a person. `parts` is ground truth."""

    time: float = 0.0
    settings: SceneSettings = SceneSettings()
    frames: dict[str, bytes] = field(default_factory=dict)  # JPEG images
    parts: tuple[dict, ...] = ()
    error: str | None = None
    playing: bool = True  # whether time was advancing when this was taken
    doing: str | None = None  # what the arm is working on
    waiting: int = 0  # jobs still in line
    log: tuple[str, ...] = ()  # finished jobs, newest first
    request: int = 0  # which scene request this answers


class _Interrupted(Exception):
    """A job was cut short by a new scene or by stopping."""


class LiveCell:
    """A workcell that runs in real time while someone is watching."""

    def __init__(self, settings: SceneSettings = SceneSettings()):
        self.playing = True
        self.speed = 1.0
        self.view = View()
        self._snapshot = Snapshot(settings=settings)
        self._pending: SceneSettings | None = settings
        self._requested = self._answered = 1
        self._jobs: deque[tuple[str, str | None]] = deque()  # (part, bin), or ("home", None)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._watched_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="live-cell", daemon=True)
        self._thread.start()

    def reset(self, settings: SceneSettings) -> None:
        """Generate a new scene; it appears in the next snapshot."""
        with self._lock:
            self._pending = settings
            self._requested += 1
            self._jobs.clear()

    def wait_until_ready(self, timeout: float = 10.0) -> Snapshot:
        """Wait for the latest requested scene (or its error) to show."""
        deadline = time.monotonic() + timeout
        while self.snapshot().request < self._requested and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.snapshot()

    def deliver(self, part: str, bin_name: str) -> None:
        """Send the arm to put a part into a bin, after any jobs already in line."""
        with self._lock:
            self._jobs.append((part, bin_name))

    def home(self) -> None:
        """Fold the arm back, after any jobs already in line."""
        with self._lock:
            self._jobs.append(("home", None))

    def cancel_waiting(self) -> None:
        """Drop the jobs in line. The arm finishes what it is doing."""
        with self._lock:
            self._jobs.clear()

    def snapshot(self) -> Snapshot:
        self._watched_at = time.monotonic()
        return self._snapshot

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        self._cell: Workcell | None = None
        self._robot: Robot | None = None
        self._settings = self._snapshot.settings
        self._error: str | None = None
        self._doing: str | None = None
        self._log: deque[str] = deque(maxlen=20)
        self._frame_started = time.monotonic()
        try:
            while not self._stop.is_set():
                with self._lock:
                    pending, self._pending = self._pending, None
                    request = self._requested
                    job = self._jobs.popleft() if self._jobs and pending is None else None
                if pending is not None:
                    self._change_scene(pending)
                    self._answered = request
                elif job is not None and self._cell is not None:
                    self._do(self._cell, *job)
                    continue
                elif self.playing and self._cell is not None and self._watched():
                    self._cell.run(self.speed / FPS)
                self._show()
        finally:
            if self._cell is not None:
                self._cell.close()

    def _watched(self) -> bool:
        return time.monotonic() - self._watched_at < IDLE_AFTER

    def _show(self) -> None:
        """Publish a snapshot, then wait until the next frame is due."""
        if self._watched():
            if self._cell is not None:
                self._snapshot = self._take_snapshot(self._cell)
            else:
                self._snapshot = Snapshot(settings=self._settings, error=self._error,
                                          request=self._answered)
        self._stop.wait(max(0.0, 1 / FPS - (time.monotonic() - self._frame_started)))
        self._frame_started = time.monotonic()

    def _change_scene(self, settings: SceneSettings) -> None:
        try:
            self._cell = self._load(self._cell, settings)
        except ValueError as problem:
            self._error = str(problem)  # keep showing the previous scene
            return
        self._settings, self._error = settings, None
        self._robot = Robot(self._cell, on_step=self._during_job)
        self._shown_at = 0.0
        self._log.clear()

    def _do(self, cell: Workcell, part: str, bin_name: str | None) -> None:
        assert self._robot is not None  # made together with the cell
        self._doing = "going home" if bin_name is None else f"{part} → {bin_name}"
        self._shown_at = cell.time
        try:
            if bin_name is None:
                result = self._robot.home()
                self._log.appendleft("arm: home" if result.ok else f"arm: failed, {result.error}")
            elif part not in cell.truth_parts:
                self._log.appendleft(f"{part}: not in this scene")
            elif cell.truth_bin_of(part) is not None:
                self._log.appendleft(f"{part}: already in a bin")
            else:
                self._log.appendleft(deliver(self._robot, part, bin_name).summary)
        except _Interrupted:
            pass
        finally:
            self._doing = None

    def _during_job(self) -> None:
        """Called by the robot after every control update: keeps to real time."""
        assert self._cell is not None
        if self._cell.time - self._shown_at < self.speed / FPS:
            return
        self._shown_at = self._cell.time
        while True:
            self._show()
            if self._stop.is_set() or self._pending is not None:
                raise _Interrupted
            if self.playing and self._watched():
                return

    @staticmethod
    def _load(cell: Workcell | None, s: SceneSettings) -> Workcell:
        # Built first, so that a bad request leaves the current scene untouched.
        new = Workcell(s.seed, s.n_parts, s.belt, belt_speed=s.belt_speed,
                       spawn_interval=s.spawn_interval)
        if cell is not None:
            cell.close()
        return new

    def _take_snapshot(self, cell: Workcell) -> Snapshot:
        frames = {name: _jpeg(cell.render(name, *FRAME_SIZE)) for name in CAMERAS}
        frames["free"] = _jpeg(cell.render(self.view.camera(), *FRAME_SIZE))
        parts = []
        for part in cell.truth_parts.values():
            bin_ = cell.truth_bin_of(part.name)
            if cell.time < part.spawn_time:
                where = "not here yet"
            elif bin_:
                where = f"bin {bin_}"
            else:
                where = "belt" if part.on_belt else "table"
            parts.append({"part": part.name, "color": part.color, "shape": part.shape,
                          "defect": part.defect or "none", "where": where})
        return Snapshot(cell.time, self._settings, frames, tuple(parts), self._error, self.playing,
                        self._doing, len(self._jobs), tuple(self._log), self._answered)


def _jpeg(pixels) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()
