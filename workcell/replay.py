"""Plays a saved job again, from any angle and at any moment (TASKS.md 4.2).

Like live.py, it runs on a thread of its own, which owns the scene and its renderer.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from workcell.kinematics import Kinematics
from workcell.layout import PART_HALF_HEIGHT
from workcell.live import FPS, IDLE_AFTER
from workcell.mission import doing, draw_parts, follow, last_seen, read_log, where_now
from workcell.recording import Recording
from workcell.scene import N_JOINTS, Workcell
from workcell.views import Choice, Frame, Painter, drawing


def saved_jobs(folder: Path) -> list[dict]:
    """The jobs that can be watched again, newest first."""
    jobs = []
    for motion in sorted(folder.glob("*/motion.npz"), reverse=True):
        try:
            events = read_log(motion.with_name("job.jsonl"))
        except OSError:
            continue
        if events:
            jobs.append({"job": motion.parent.name, "instruction": events[0]["instruction"],
                         "state": follow(events).state})
    return jobs


@dataclass(frozen=True)
class Scene:
    """One moment of a saved job, for display."""

    job: str | None = None
    start: float = 0.0  # the job's first and last moment, in simulated seconds
    end: float = 0.0
    time: float = 0.0
    playing: bool = False
    frames: dict[str, Frame] = field(default_factory=dict)
    main: str = "front"
    drawing: dict | None = None
    events: tuple[dict, ...] = ()  # up to this moment
    marks: tuple[dict, ...] = ()  # when parts were checked and placed, over the whole job
    step: dict | None = None
    error: str | None = None


class Player:
    def __init__(self, folder: Path, height: int = 720):
        self._folder = folder
        self._height = height
        self.choice = Choice()
        self.speed = 1.0
        self.scene = Scene()
        self._wanted: str | None = None
        self._playing = False
        self._seek: float | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._watched_at = 0.0
        self._thread = threading.Thread(target=self._run, name="replay", daemon=True)
        self._thread.start()

    def open(self, job: str, at: float | None = None, play: bool = True) -> None:
        """Load a saved job, or go on with it if it is open already."""
        if job not in {saved["job"] for saved in saved_jobs(self._folder)}:
            raise ValueError("there is no such saved job")
        with self._lock:
            self._wanted, self._seek, self._playing = job, at, play

    def seek(self, time: float) -> None:
        with self._lock:
            self._seek = time

    def play(self, on: bool) -> None:
        """Playing from the end starts over."""
        with self._lock:
            if on and self.scene.time >= self.scene.end and self._seek is None:
                self._seek = self.scene.start
            self._playing = on

    def snapshot(self) -> Scene:
        self._watched_at = time.monotonic()
        return self.scene

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        cell: Workcell | None = None
        opened, now, last = None, 0.0, time.monotonic()
        due = last
        try:
            while not self._stop.is_set():
                began = time.monotonic()
                with self._lock:
                    wanted, seek, self._seek = self._wanted, self._seek, None
                if wanted != opened:
                    opened = wanted
                    try:
                        recording = Recording(self._folder / str(wanted))
                        events = read_log(self._folder / str(wanted) / "job.jsonl")
                        new = recording.settings.build()
                    except (OSError, ValueError, KeyError, TypeError) as problem:
                        self.scene = Scene(wanted, error=f"This job cannot be opened: {problem}")
                        opened_well = False
                    else:
                        if cell is not None:
                            cell.close()
                        cell, painter = new, Painter(new, self._height)
                        tips = self._tips(cell, recording)
                        now, opened_well = float(recording.times[0]), True
                if (cell is None or not opened_well
                        or began - self._watched_at > IDLE_AFTER):
                    last = time.monotonic()
                    self._stop.wait(0.05)
                    continue
                start, end = float(recording.times[0]), float(recording.times[-1])
                if self._playing:
                    now += (began - last) * self.speed
                last = began
                if seek is not None:
                    now = seek
                now = min(max(now, start), end)
                if now >= end:
                    self._playing = False
                cell.show(now, recording.at(now))
                self.scene = self._draw(cell, painter, recording, tips, events, now, str(opened))
                due = max(due + 1 / FPS, time.monotonic() - 1 / FPS)
                self._stop.wait(max(0.0, due - time.monotonic()))
        finally:
            if cell is not None:
                cell.close()

    @staticmethod
    def _tips(cell: Workcell, recording: Recording) -> np.ndarray:
        """Where the cup was at each saved moment."""
        arm = Kinematics(cell.model)
        return np.array([arm.forward(joints[:N_JOINTS])[0] for joints in recording.joints])

    def _draw(self, cell: Workcell, painter: Painter, recording: Recording, tips: np.ndarray,
              events: Sequence[dict], now: float, job: str) -> Scene:
        choice = self.choice
        # Times in the log are rounded, so the last ones can be just after the end.
        done = tuple(e for e in events if now >= recording.times[-1]
                     or e["time"] + e.get("seconds", 0.0) <= now + 1e-6)
        board = follow(done)
        seen_at, seen = last_seen(done)
        frames = painter.draw(choice, lambda image, camera: draw_parts(
            image, camera, seen_at, seen, board, now))
        under_way = next((e for e in events if e["kind"] == "tool"
                          and e["time"] <= now < e["time"] + e["seconds"] - 1e-6), None)
        thoughts = None
        camera = painter.camera(choice)
        if camera is not None and under_way and under_way["tool"] in ("inspect", "pick", "place"):
            tool, given = under_way["tool"], under_way["args"]
            first, here, last = (int(np.searchsorted(recording.times, t)) for t in (
                under_way["time"], now, under_way["time"] + under_way["seconds"]))
            leg = tips[first:last + 1]
            lowest = first + int(leg[:, 2].argmin()) if len(leg) else here
            goal = lowest if tool != "inspect" and here < lowest else last
            held = here >= lowest and under_way["result"]["ok"] if tool == "pick" else (
                here <= lowest if tool == "place" else False)
            part = None
            known = next((p for p in seen if p["id"] == given.get("part_id")), None)
            if held:
                part = tips[min(here, len(tips) - 1)] - (0, 0, PART_HALF_HEIGHT)
            elif known:
                part = where_now(known, seen_at, now)
            thoughts = drawing(camera, doing(board, tool, given), part,
                               tips[here:goal + 1:2], given.get("bin"))
        marks = tuple({"time": e["time"], "damaged": bool(e["result"].get("defect"))}
                      for e in events if e["kind"] == "tool" and e["result"]["ok"]
                      and e["tool"] in ("inspect", "place"))
        step = {"tool": under_way["tool"], "args": under_way["args"]} if under_way else None
        return Scene(job, float(recording.times[0]), float(recording.times[-1]), now,
                     self._playing, frames, choice.main, thoughts, done, marks, step)
