"""Runs a workcell in real time on a background thread, for the dashboard.

One thread owns the simulation and its renderer, because OpenGL contexts belong to a
thread. The dashboard only sends it settings and reads the latest snapshot.
"""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass, field

import mujoco
from PIL import Image

from workcell.scene import Workcell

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


class LiveCell:
    """A workcell that runs in real time while someone is watching."""

    def __init__(self, settings: SceneSettings = SceneSettings()):
        self.playing = True
        self.speed = 1.0
        self.view = View()
        self._snapshot = Snapshot(settings=settings)
        self._pending: SceneSettings | None = settings
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._watched_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="live-cell", daemon=True)
        self._thread.start()

    def reset(self, settings: SceneSettings) -> None:
        """Generate a new scene; it appears in the next snapshot."""
        with self._lock:
            self._pending = settings

    def snapshot(self) -> Snapshot:
        self._watched_at = time.monotonic()
        return self._snapshot

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        cell: Workcell | None = None
        settings, error = self._snapshot.settings, None
        try:
            while not self._stop.is_set():
                started = time.monotonic()
                if started - self._watched_at > IDLE_AFTER:
                    self._stop.wait(0.1)
                    continue
                with self._lock:
                    pending, self._pending = self._pending, None
                playing = self.playing
                if pending is not None:
                    try:
                        cell = self._load(cell, pending)
                        settings, error = pending, None
                    except ValueError as problem:
                        error = str(problem)  # keep showing the previous scene
                elif playing and cell is not None:
                    cell.run(self.speed / FPS)
                if cell is not None:
                    self._snapshot = self._take_snapshot(cell, settings, error, playing)
                else:
                    self._snapshot = Snapshot(settings=settings, error=error, playing=playing)
                self._stop.wait(max(0.0, 1 / FPS - (time.monotonic() - started)))
        finally:
            if cell is not None:
                cell.close()

    @staticmethod
    def _load(cell: Workcell | None, s: SceneSettings) -> Workcell:
        # Built first, so that a bad request leaves the current scene untouched.
        new = Workcell(s.seed, s.n_parts, s.belt, belt_speed=s.belt_speed)
        if cell is not None:
            cell.close()
        return new

    def _take_snapshot(self, cell: Workcell, settings, error, playing) -> Snapshot:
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
        return Snapshot(cell.time, settings, frames, tuple(parts), error, playing)


def _jpeg(pixels) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()
