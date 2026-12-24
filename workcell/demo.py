"""Demos that run from the command line and save a video.

python -m workcell.demo --week1            a scripted run: every part goes into bin A
python -m workcell.demo --week1 --gif outputs/week1.gif
python -m workcell.demo "good blue parts to B, damaged to reject"
python -m workcell.demo "put the red parts in bin A" --gif outputs/job.gif
python -m workcell.demo --ai "clean up the table"     with the AI planner (costs money)
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import imageio.v2 as imageio
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from workcell.chaos import ChaoticWorkcell
from workcell.inspection import Inspector, check_close_up
from workcell.log import EventLog
from workcell.mission import describe
from workcell.offline_planner import OfflinePlanner
from workcell.scene import Workcell
from workcell.scripted import deliver, visible_from
from workcell.skills import Robot
from workcell.tools import Planner, run_job

VIDEO_FPS = 30
GIF_FPS = 8
GIF_SPEED = 6.0  # times real time
VIDEO_SIZE = (1280, 720)
GIF_SIZE = (480, 270)
PAGE_GIF_SIZE = (800, 450)  # larger, because there is text to read


class Recorder:
    """Saves what a camera sees, at a multiple of real time. Used as the robot's `on_step`."""

    def __init__(self, cell: Workcell, path: Path, interval: float, size: tuple[int, int],
                 draw: Callable | None = None, **options: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._cell, self._size = cell, size
        self._draw = draw or (lambda: cell.render("front", *VIDEO_SIZE))
        self._interval = interval  # simulated seconds between frames
        self._next = 0.0
        self._writer = imageio.get_writer(path, **options)

    def __call__(self) -> None:
        if self._cell.time >= self._next:
            image = self._draw()
            if self._size != VIDEO_SIZE:
                small = Image.fromarray(image).resize(self._size, Image.Resampling.LANCZOS)
                image = np.asarray(small)
            self._writer.append_data(image)
            self._next += self._interval

    def close(self) -> None:
        self._writer.close()


def week1(
    seed: int = 3, n_parts: int = 8, video: Path | None = None, gif: Path | None = None,
    speed: float = 2.0,
) -> dict:
    """Put every part into bin A, taking belt parts as they arrive. Returns a report."""
    cell = Workcell(seed, n_parts)
    recorders = []
    if video:
        recorders.append(Recorder(cell, video, speed / VIDEO_FPS, VIDEO_SIZE,
                                  fps=VIDEO_FPS, macro_block_size=8))
    if gif:
        recorders.append(Recorder(cell, gif, GIF_SPEED / GIF_FPS, GIF_SIZE, mode="I",
                                  duration=1000 / GIF_FPS, loop=0, subrectangles=True))

    def record() -> None:
        for recorder in recorders:
            recorder()

    robot = Robot(cell, on_step=record)
    belt = [n for n, p in cell.truth_parts.items() if p.on_belt]
    table = [n for n in cell.truth_parts if n not in belt]
    deliveries = []
    try:
        while belt or table:
            # Belt parts do not wait, so table parts are done in the gaps between them.
            belt_first = belt and (not table or cell.time + 2 > visible_from(cell, belt[0]))
            name = belt.pop(0) if belt_first else table.pop(0)
            delivery = deliver(robot, name, "A")
            deliveries.append(delivery)
            print(f"{cell.time:6.1f} s  {delivery.summary}", flush=True)
        home = robot.home()
    finally:
        for recorder in recorders:
            recorder.close()
        cell.close()
    return {
        "demo": "week1", "seed": seed, "parts": n_parts,
        "delivered": sum(cell.truth_bin_of(n) == "A" for n in cell.truth_parts),
        "caught_on_the_move": sum(d.result.ok and d.picked_from == "moving belt"
                                  for d in deliveries),
        "returned_home": home.ok, "simulated_seconds": round(cell.time, 1),
        "steps": [d.summary for d in deliveries],
    }


class Dashboard:
    """Draws a job as one picture: the cell, the overhead view, the last close-up, the steps."""

    LINES = 9

    def __init__(self, cell: Workcell, instruction: str):
        self._cell, self._instruction = cell, instruction
        self._lines: list[str] = []
        self._fonts = {size: ImageFont.load_default(size) for size in (15, 18, 22)}
        self.robot: Robot | None = None  # set once it exists; its close-ups are shown

    def on_event(self, event: dict) -> None:
        line = describe(event)
        if line:
            self._lines.append(f"{event['time']:6.1f} s  {line}")
            print(self._lines[-1], flush=True)

    def draw(self) -> np.ndarray:
        """1280 x 720."""
        page = Image.new("RGB", VIDEO_SIZE, (24, 27, 33))
        pen = ImageDraw.Draw(page)
        pen.text((20, 12), self._instruction, font=self._fonts[22], fill=(255, 255, 255))
        for camera, box in (("front", (20, 50, 832, 468)), ("overhead", (872, 50, 388, 291))):
            left, top, width, height = box
            page.paste(Image.fromarray(self._cell.render(camera, width, height)), (left, top))
        pen.text((872, 352), "Last close-up", font=self._fonts[15], fill=(160, 168, 180))
        if self.robot is not None and self.robot.close_up is not None:
            page.paste(Image.fromarray(self.robot.close_up).resize((320, 320)), (872, 378))
        for i, line in enumerate(self._lines[-self.LINES:]):
            pen.text((20, 530 + 20 * i), line, font=self._fonts[15], fill=(214, 220, 228))
        return np.asarray(page)


def follow_instruction(
    instruction: str, seed: int = 3, n_parts: int = 8, ai: bool = False,
    video: Path | None = None, speed: float = 2.0, gif: Path | None = None, chaos: float = 0.0,
) -> dict:
    """Carry out an instruction using only the cameras. Returns a report.

    `chaos` is the chance of each kind of fault at every pick (chaos.py).
    """
    planner: Planner = OfflinePlanner()
    inspector: Inspector = check_close_up
    if ai:
        from workcell.ai import AIInspector
        from workcell.ai_planner import AIPlanner
        planner, inspector = AIPlanner(), AIInspector()
    cell = ChaoticWorkcell(seed, n_parts, chaos=chaos, varied=True)
    page = Dashboard(cell, instruction)
    recorders = []
    if video:
        recorders.append(Recorder(cell, video, speed / VIDEO_FPS, VIDEO_SIZE, draw=page.draw,
                                  fps=VIDEO_FPS, macro_block_size=8))
    if gif:
        recorders.append(Recorder(cell, gif, GIF_SPEED / GIF_FPS, PAGE_GIF_SIZE, draw=page.draw,
                                  mode="I", duration=1000 / GIF_FPS, loop=0, subrectangles=True))

    def record() -> None:
        for recorder in recorders:
            recorder()

    robot = page.robot = Robot(cell, on_step=record, inspector=inspector)
    log = EventLog(video.with_suffix(".jsonl") if video else None, page.on_event)
    # For people to see; the robot is not told.
    cell.on_fault = lambda fault: log.add("fault", cell.time, **fault)
    try:
        result = run_job(planner, instruction, robot, log)
    finally:
        for recorder in recorders:
            recorder.close()
        cell.close()
    return {"instruction": instruction, "planner": planner.name, "seed": seed, "parts": n_parts,
            "chaos": chaos, "faults": cell.faults, "ok": result.ok, "refused": result.refused,
            "summary": result.summary, "simulated_seconds": result.seconds, "job": result.parts}


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workcell.demo", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("instruction", nargs="?", help="what the robot should do, in plain English")
    parser.add_argument("--week1", action="store_true",
                        help="run the scripted Week 1 demo instead of an instruction")
    parser.add_argument("--ai", action="store_true", help="plan and inspect with the AI model; "
                        "calls are billed to your account")
    parser.add_argument("--chaos", type=float, nargs="?", const=0.25, default=0.0, metavar="0-1",
                        help="let things go wrong: the chance of each kind of fault at every "
                        "pick (0.25 if you give no number)")
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--parts", type=int, default=8, choices=range(1, 9), metavar="1-8",
                        help="bin A is tested with up to 8 parts")
    parser.add_argument("--out", type=Path,
                        help="video file; a report with the seed is saved beside it as .json "
                        "(default: in outputs/)")
    parser.add_argument("--gif", type=Path, help="also save a small, faster GIF")
    args = parser.parse_args(arguments)
    if args.week1 == bool(args.instruction):
        parser.error('give an instruction in quotes, or --week1')
    if not 0 <= args.chaos <= 1:
        parser.error("--chaos must be between 0 and 1")
    if args.instruction:
        out = args.out or Path("outputs/job.mp4")
        report = follow_instruction(args.instruction, args.seed, args.parts, args.ai, out,
                                    gif=args.gif, chaos=args.chaos)
        out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
        print(f"Video: {out}\nSteps: {out.with_suffix('.jsonl')}")
        return 0 if report["ok"] else 1
    args.out = args.out or Path("outputs/week1.mp4")

    report = week1(args.seed, args.parts, args.out, args.gif)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"\n{report['delivered']} of {report['parts']} parts in bin A, "
          f"{report['caught_on_the_move']} caught on the moving belt (seed {args.seed})")
    print(f"Video: {args.out}")
    return 0 if report["delivered"] == report["parts"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
