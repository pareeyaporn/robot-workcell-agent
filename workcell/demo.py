"""Demos that run from the command line and save a video.

python -m workcell.demo --week1            a scripted run: every part goes into bin A
python -m workcell.demo --week1 --gif docs/demo.gif
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import imageio.v2 as imageio
import numpy as np
from PIL import Image

from workcell.scene import Workcell
from workcell.scripted import deliver, visible_from
from workcell.skills import Robot

VIDEO_FPS = 30
GIF_FPS = 8
GIF_SPEED = 6.0  # times real time
VIDEO_SIZE = (1280, 720)
GIF_SIZE = (480, 270)


class Recorder:
    """Saves what a camera sees, at a multiple of real time. Used as the robot's `on_step`."""

    def __init__(self, cell: Workcell, path: Path, interval: float, size, **options):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._cell, self._size = cell, size
        self._interval = interval  # simulated seconds between frames
        self._next = 0.0
        self._writer = imageio.get_writer(path, **options)

    def __call__(self) -> None:
        if self._cell.time >= self._next:
            image = self._cell.render("front", *VIDEO_SIZE)
            if self._size != VIDEO_SIZE:
                image = np.asarray(Image.fromarray(image).resize(self._size, Image.LANCZOS))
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

    def record():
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


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workcell.demo", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--week1", action="store_true", required=True,
                        help="run the scripted Week 1 demo (the only one so far)")
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--parts", type=int, default=8, choices=range(1, 9), metavar="1-8",
                        help="bin A is tested with up to 8 parts")
    parser.add_argument("--out", type=Path, default=Path("outputs/week1.mp4"),
                        help="video file; a report with the seed is saved beside it as .json")
    parser.add_argument("--gif", type=Path, help="also save a small, faster GIF")
    args = parser.parse_args(arguments)

    report = week1(args.seed, args.parts, args.out, args.gif)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"\n{report['delivered']} of {report['parts']} parts in bin A, "
          f"{report['caught_on_the_move']} caught on the moving belt (seed {args.seed})")
    print(f"Video: {args.out}")
    return 0 if report["delivered"] == report["parts"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
