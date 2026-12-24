"""Runs a workcell in real time on a background thread, for the dashboard.

One thread owns the simulation and its renderer, because OpenGL contexts belong to a
thread. The dashboard only sends it settings and reads the latest snapshot.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from workcell.accuracy import check_job
from workcell.chaos import ChaoticWorkcell
from workcell.inspection import check_close_up
from workcell.log import EventLog
from workcell.mission import doing, draw_parts, follow, last_seen, where_now
from workcell.offline_planner import OfflinePlanner
from workcell.operator import Operator
from workcell.recording import Recorder, SceneSettings
from workcell.run_benchmark import Truth
from workcell.scene import Workcell
from workcell.scripted import deliver
from workcell.skills import Robot, Stopped
from workcell.tools import Planner, run_job
from workcell.views import Choice, Frame, Painter, drawing

FPS = 24
IDLE_AFTER = 3.0  # seconds without a viewer before the simulation waits


@dataclass(frozen=True)
class Snapshot:
    """The latest state, for display to a person. `parts` is ground truth."""

    time: float = 0.0
    settings: SceneSettings = SceneSettings()
    frames: dict[str, Frame] = field(default_factory=dict)  # by the name of the view
    main: str = "front"  # which of them is the large one
    drawing: dict | None = None  # what the robot is thinking, for the large view
    parts: tuple[dict, ...] = ()
    error: str | None = None
    playing: bool = True  # whether time was advancing when this was taken
    doing: str | None = None  # what the arm is working on
    waiting: int = 0  # jobs still in line
    log: tuple[str, ...] = ()  # finished jobs, newest first
    request: int = 0  # which scene request this answers
    events: tuple[dict, ...] = ()  # the log of the latest instruction
    step: dict | None = None  # the tool that is running now, and its arguments
    holding: bool = False  # whether a part is in the cup
    question: dict | None = None  # what the robot asks you: "question" and "options"
    job: str | None = None  # the folder that the latest instruction is saved in


class _Interrupted(Exception):
    """A job was cut short by a new scene or by stopping."""


class LiveCell:
    """A workcell that runs in real time while someone is watching.

    Every instruction is saved in `save_to`, if given: its event log, and what the cameras
    showed at each step.
    """

    def __init__(self, settings: SceneSettings = SceneSettings(), save_to: Path | None = None,
                 height: int = 720):
        self._save_to = save_to
        self._height = height  # of the large view, in pixels
        self.playing = True
        self.speed = 1.0
        self.choice = Choice()  # which views to draw
        self._snapshot = Snapshot(settings=settings)
        self._pending: SceneSettings | None = settings
        self._requested = self._answered = 1
        self._jobs: deque[tuple] = deque()  # what to do, and its arguments
        self._operator: Operator | None = None  # while an instruction is carried out
        self._stop_job = threading.Event()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._watched_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="live-cell", daemon=True)
        self._thread.start()

    def reset(self, settings: SceneSettings, *jobs: tuple) -> None:
        """Generate a new scene; it appears in the next snapshot. `jobs` start as soon as it does,
        so the same demo goes the same way each time."""
        with self._lock:
            self._pending = settings
            self._requested += 1
            self._jobs.clear()
            self._jobs.extend(jobs)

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

    def instruct(self, instruction: str, ai: bool = False, plan: Sequence[str] = ()) -> None:
        """Have a planner carry out an instruction. With `ai`, calls are billed, and it keeps to
        the `plan` that it showed before, if any."""
        with self._lock:
            self._jobs.append(("instruct", instruction, ai, *([tuple(plan)] if plan else [])))

    def change(self, instruction: str) -> None:
        """Change the instruction of the job that is running. The arm finishes its step first."""
        operator = self._operator
        if operator is None:
            raise ValueError("no instruction is running")
        operator.change(instruction)

    def answer(self, text: str) -> None:
        """Answer the robot's question."""
        operator = self._operator
        if operator is None:
            raise ValueError("there is no question to answer")
        operator.answer(text)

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
        """The latest state, for the page."""
        self._watched_at = time.monotonic()
        return self._snapshot

    def stop(self) -> None:
        """End the thread that runs the cell."""
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        self._cell: Workcell | None = None
        self._robot: Robot | None = None
        self._settings = self._snapshot.settings
        self._error: str | None = None
        self._doing: str | None = None
        self._step: dict | None = None
        self._events: list[dict] = []
        self._job_log: EventLog | None = None  # of the latest instruction in this scene
        self._recorder: Recorder | None = None  # of the same
        self._job: str | None = None  # the folder of the same
        self._log: deque[str] = deque(maxlen=20)
        self._due = time.monotonic()  # when the next frame should start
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
                    if self._recorder is not None and self._cell.attached:
                        self._recorder.add(self._cell)  # until the held part is put down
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
        # Counting from when it was due makes up for waiting a little too long each time.
        self._due = max(self._due + 1 / FPS, time.monotonic() - 1 / FPS)
        self._stop.wait(max(0.0, self._due - time.monotonic()))

    def _change_scene(self, settings: SceneSettings) -> None:
        try:
            # Built first, so that a bad request leaves the current scene untouched.
            new = settings.build()
        except ValueError as problem:
            self._error = str(problem)  # keep showing the previous scene
            return
        if self._cell is not None:
            self._cell.close()
        self._cell = new
        self._settings, self._error = settings, None
        self._robot = Robot(self._cell, on_step=self._during_job,
                            should_stop=self._stop_job.is_set)
        self._painter = Painter(self._cell, self._height)
        self._events, self._job_log, self._recorder, self._job = [], None, None, None
        self._shown_at = 0.0
        self._log.clear()

    def _do(self, cell: Workcell, kind: str, *details: Any) -> None:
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
                self._step = {"tool": "place", "args": {"bin": details[0]}}
                try:
                    result = robot.place(details[0])
                finally:
                    if self._recorder is not None:
                        self._recorder.save(cell)
                if self._job_log is not None:  # it belongs to the job that was stopped
                    self._job_log.add("tool", started, tool="place", args={"bin": details[0]},
                                      result={"ok": result.ok, "error": result.error},
                                      seconds=round(cell.time - started, 2),
                                      why="You chose this bin after stopping the job.")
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
                self._job_log = self._recorder = None  # this is not part of that job
                line = deliver(robot, *details).summary
            self._log.appendleft(line)
        except Stopped:
            self._log.appendleft(f"stopped: {self._doing}")
        except _Interrupted:
            pass
        finally:
            self._doing = self._step = None

    def _carry_out(self, robot: Robot, instruction: str, ai: bool,
                   plan: Sequence[str] = ()) -> str:
        """Run a planner from instruction to report. Returns a line for the list of jobs."""
        planner: Planner = OfflinePlanner()
        robot.inspector, robot.close_up = check_close_up, None
        if ai:
            from workcell.ai import AIInspector
            from workcell.ai_planner import AIPlanner
            planner, robot.inspector = AIPlanner(agreed=plan), AIInspector()
        path = self._recorder = self._job = None
        if self._save_to:
            path = self._save_to / f"{datetime.now():%Y-%m-%d_%H-%M-%S}" / "job.jsonl"
            self._recorder, self._job = Recorder(path.parent, self._settings), path.parent.name
        self._events = []
        assert self._cell is not None
        truth = Truth(self._cell, robot)  # only to check the job when it is over

        def on_event(event: dict) -> None:
            self._step = None
            truth(event)
            self._events.append(event)

        def on_start(tool: str, arguments: dict) -> None:
            self._step = {"tool": tool, "args": arguments}

        log = self._job_log = EventLog(path, on_event, on_start)
        cell = robot.cell
        if isinstance(cell, ChaoticWorkcell):  # for people to see; the robot is not told
            cell.on_fault = lambda fault: log.add("fault", cell.time, **fault)
        try:
            operator = self._operator = Operator()
            result = run_job(planner, instruction, robot, log, operator,
                             backup=OfflinePlanner() if ai else None)
            log.add("check", cell.time, found=check_job(
                self._cell, truth, result.tally, instruction,
                any(event["kind"] == "change" for event in self._events)))
            if operator.has_changed:
                self._operator = None
                return f"failed: the job was done before \"{operator.take_change()}\""
        except Stopped:
            holding = " It still holds a part." if robot.cell.attached else ""
            step = self._step  # a pick that was cut short may have got hold of its part
            held = step["args"]["part_id"] if (
                robot.cell.attached and step and step["tool"] == "pick") else None
            log.add("end", robot.cell.time, ok=False, problem="stopped", tokens={},
                    summary=f"Stopped by the operator.{holding}", held=held)
            raise
        finally:
            self._operator = None
            if self._recorder is not None and self._cell is not None:
                self._recorder.save(self._cell)
        return f"{'' if result.ok or result.refused else 'failed: '}{instruction}"

    def _during_job(self) -> None:
        """Called by the robot after every control update: keeps to real time."""
        assert self._cell is not None
        if self._recorder is not None:
            self._recorder.add(self._cell)
        if self._stop_job.is_set():
            return  # the robot sees this too, and comes to rest
        moment = self.speed / FPS  # simulated time per frame
        if self._cell.time - self._shown_at < moment:
            return
        self._shown_at = max(self._shown_at + moment, self._cell.time - moment)
        while True:
            self._show()
            if self._stop.is_set() or self._pending is not None:
                raise _Interrupted
            if self._stop_job.is_set() or (self.playing and self._watched()):
                return

    def _take_snapshot(self, cell: Workcell) -> Snapshot:
        choice, events = self.choice, tuple(self._events)
        board = follow(events)
        seen_at, seen = last_seen(events)
        frames = self._painter.draw(choice, lambda image, camera: draw_parts(
            image, camera, seen_at, seen, board, cell.time) if events else image)
        step = self._step
        thoughts = None
        camera = self._painter.camera(choice)
        if camera is not None and step and step["tool"] in ("inspect", "pick", "place"):
            assert self._robot is not None
            part: Sequence[float] | np.ndarray | None = None
            if cell.attached:
                part = self._robot.held_at()
            elif "part_id" in step["args"]:
                known = next((p for p in seen if p["id"] == step["args"]["part_id"]), None)
                part = where_now(known, seen_at, cell.time) if known else None
            thoughts = drawing(camera, doing(board, step["tool"], step["args"]), part,
                               self._robot.path_ahead(), step["args"].get("bin"))
        parts = []
        for true in cell.truth_parts.values():
            bin_ = cell.truth_bin_of(true.name)
            if cell.time < true.spawn_time:
                where = "not here yet"
            elif bin_:
                where = f"bin {bin_}"
            else:
                where = "belt" if true.on_belt else "table"
            parts.append({"part": true.name, "color": true.color, "shape": true.shape,
                          "defect": true.defect or "none", "where": where})
        return Snapshot(cell.time, self._settings, frames, choice.main, thoughts, tuple(parts),
                        self._error, self.playing, self._doing, len(self._jobs),
                        tuple(self._log), self._answered, events, step, cell.attached,
                        self._operator.question if self._operator else None, self._job)
