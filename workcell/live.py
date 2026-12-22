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
from datetime import datetime
from pathlib import Path

import mujoco
from PIL import Image

from workcell.inspection import check_close_up
from workcell.log import EventLog
from workcell.mission import draw_parts, follow, last_seen
from workcell.offline_planner import OfflinePlanner
from workcell.perception import Camera
from workcell.scene import Workcell
from workcell.scripted import deliver
from workcell.skills import Robot, Stopped
from workcell.tools import Planner, run_job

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
    events: tuple[dict, ...] = ()  # the log of the latest instruction
    step: str | None = None  # the tool that is running now
    close_up: bytes | None = None  # the last one taken, as JPEG
    holding: bool = False  # whether a part is in the cup


class _Interrupted(Exception):
    """A job was cut short by a new scene or by stopping."""


class LiveCell:
    """A workcell that runs in real time while someone is watching.

    Every instruction is saved in `save_to`, if given: its event log, and what the cameras
    showed at each step.
    """

    def __init__(self, settings: SceneSettings = SceneSettings(), save_to: Path | None = None):
        self._save_to = save_to
        self.playing = True
        self.speed = 1.0
        self.view = View()
        self._snapshot = Snapshot(settings=settings)
        self._pending: SceneSettings | None = settings
        self._requested = self._answered = 1
        self._jobs: deque[tuple] = deque()  # what to do, and its arguments
        self._stop_job = threading.Event()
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
            self._jobs.append(("deliver", part, bin_name))

    def home(self) -> None:
        """Fold the arm back, after any jobs already in line."""
        with self._lock:
            self._jobs.append(("home",))

    def instruct(self, instruction: str, ai: bool = False) -> None:
        """Have a planner carry out an instruction. With `ai`, calls are billed."""
        with self._lock:
            self._jobs.append(("instruct", instruction, ai))

    def put_down(self, bin_name: str) -> None:
        """Put the part that is in the cup into a bin."""
        with self._lock:
            self._jobs.append(("put_down", bin_name))

    def stop_job(self) -> None:
        """Stop the arm now, and drop the jobs in line. It keeps hold of a part it carries."""
        with self._lock:
            self._jobs.clear()
            self._stop_job.set()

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
        self._step: str | None = None
        self._events: list[dict] = []
        self._job_log: EventLog | None = None  # of the latest instruction in this scene
        self._log: deque[str] = deque(maxlen=20)
        self._frame_started = time.monotonic()
        try:
            while not self._stop.is_set():
                with self._lock:
                    pending, self._pending = self._pending, None
                    request = self._requested
                    job = self._jobs.popleft() if self._jobs and pending is None else None
                    if job is not None:
                        self._stop_job.clear()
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
        self._robot = Robot(self._cell, on_step=self._during_job,
                            should_stop=self._stop_job.is_set)
        self._overhead = Camera(*self._cell.camera_calibration("overhead"), FRAME_SIZE)
        self._events, self._job_log = [], None
        self._shown_at = 0.0
        self._log.clear()

    def _do(self, cell: Workcell, kind: str, *details) -> None:
        assert self._robot is not None  # made together with the cell
        robot = self._robot
        self._doing = {"home": "going home", "put_down": "putting the part down",
                       "deliver": " → ".join(map(str, details)),
                       "instruct": str(details[0]) if details else ""}[kind]
        self._shown_at = cell.time
        try:
            if kind == "home":
                result = robot.home()
                line = "arm: home" if result.ok else f"arm: failed, {result.error}"
            elif kind == "put_down":
                started = cell.time
                result = robot.place(details[0])
                if self._job_log is not None:  # it belongs to the job that was stopped
                    self._job_log.add("tool", started, tool="place", args={"bin": details[0]},
                                      result={"ok": result.ok, "error": result.error},
                                      seconds=round(cell.time - started, 2))
                line = (f"put the part in {details[0]}" if result.ok
                        else f"put down: failed, {result.error}")
            elif cell.attached:
                line = "failed: the arm still holds a part. Put it in a bin first"
            elif kind == "instruct":
                line = self._carry_out(robot, *details)
            elif details[0] not in cell.truth_parts:
                line = f"{details[0]}: not in this scene"
            elif cell.truth_bin_of(details[0]) is not None:
                line = f"{details[0]}: already in a bin"
            else:
                line = deliver(robot, *details).summary
            self._log.appendleft(line)
        except Stopped:
            self._log.appendleft(f"stopped: {self._doing}")
        except _Interrupted:
            pass
        finally:
            self._doing = self._step = None

    def _carry_out(self, robot: Robot, instruction: str, ai: bool) -> str:
        """Run a planner from instruction to report. Returns a line for the list of jobs."""
        planner: Planner = OfflinePlanner()
        robot.inspector, robot.close_up = check_close_up, None
        if ai:
            from workcell.ai import AIInspector
            from workcell.ai_planner import AIPlanner
            planner, robot.inspector = AIPlanner(), AIInspector()
        path = None
        if self._save_to:
            path = self._save_to / f"{datetime.now():%Y-%m-%d_%H-%M-%S}" / "job.jsonl"
        self._events = []

        def on_event(event: dict) -> None:
            self._step = None
            self._events.append(event)
            if path:
                for view in ("front", "seen"):
                    if view in self._snapshot.frames:
                        frame = path.with_name(f"step_{event['step']:03}_{view}.jpg")
                        frame.write_bytes(self._snapshot.frames[view])

        def on_start(tool: str, arguments: dict) -> None:
            self._step = f"{tool} {' '.join(str(v) for v in arguments.values())}".strip()

        log = self._job_log = EventLog(path, on_event, on_start)
        try:
            result = run_job(planner, instruction, robot, log)
        except Stopped:
            holding = " It still holds a part." if robot.cell.attached else ""
            log.add("end", robot.cell.time, ok=False, problem="stopped", tokens={},
                    summary=f"Stopped by the operator.{holding}")
            raise
        return f"{'' if result.ok or result.refused else 'failed: '}{instruction}"

    def _during_job(self) -> None:
        """Called by the robot after every control update: keeps to real time."""
        assert self._cell is not None
        if self._stop_job.is_set():
            return  # the robot sees this too, and comes to rest
        if self._cell.time - self._shown_at < self.speed / FPS:
            return
        self._shown_at = self._cell.time
        while True:
            self._show()
            if self._stop.is_set() or self._pending is not None:
                raise _Interrupted
            if self._stop_job.is_set() or (self.playing and self._watched()):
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
        events = tuple(self._events)
        if events:
            board = follow(events)
            seen_at, seen = last_seen(events)
            frames["seen"] = _jpeg(draw_parts(cell.render("overhead", *FRAME_SIZE), self._overhead,
                                              seen_at, seen, board, cell.time))
        close_up = self._robot.close_up if self._robot is not None else None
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
                        self._doing, len(self._jobs), tuple(self._log), self._answered,
                        events, self._step, None if close_up is None else _jpeg(close_up),
                        cell.attached)


def _jpeg(pixels) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()
