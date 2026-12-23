"""Makes a web page of saved jobs that anyone can open: no install, no AI key, no cost (3.4, 4.3).

python -m workcell.share                        the examples, made again from their seeds
python -m workcell.share 2026-12-23_09-30-00    jobs saved by mission control
python -m workcell.share --out docs/replay      where to put it (this is the default)

The page is a folder of plain files. Open its index.html, or put it on any web host. It holds
videos from every angle, and what the robot knew, did and thought at each moment.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import shutil
from dataclasses import asdict
from functools import partial
from pathlib import Path

import imageio.v2 as imageio
import numpy as np
from PIL import Image

from workcell.log import EventLog
from workcell.mission import doing, draw_parts, follow, last_seen, read_log
from workcell.offline_planner import OfflinePlanner
from workcell.operator import Operator
from workcell.perception import Camera
from workcell.recording import Recorder, Recording, SceneSettings
from workcell.replay import Story
from workcell.skills import Robot
from workcell.tools import run_job
from workcell.views import LABELS, ORBITS, Choice, Painter

WEB = Path(__file__).parent / "web"
FPS = 20
THOUGHTS_PER_SECOND = 10
HEIGHT = 540
CRF = "31"  # how hard the videos are squeezed: higher is smaller

# What to ask, in which scene, and what to say once a tool has worked for the first time.
EXAMPLES: list[tuple[str, SceneSettings, tuple[str, str] | None]] = [
    ("good blue parts to B, damaged to reject", SceneSettings(seed=3, n_parts=8), None),
    ("put all parts in A", SceneSettings(seed=12, n_parts=5, belt=False),
     ("place", "actually, put those in B")),
]


def record(instruction: str, settings: SceneSettings, folder: Path,
           change: tuple[str, str] | None = None) -> None:
    """Carry out an instruction with the offline planner, and save it like mission control does."""
    cell = settings.build()
    recorder, operator = Recorder(folder, settings), Operator()
    changes = [change] if change else []

    def on_event(event: dict) -> None:
        if changes and event.get("tool") == changes[0][0] and event["result"]["ok"]:
            operator.change(changes.pop()[1])

    robot = Robot(cell, on_step=lambda: recorder.add(cell))
    log = EventLog(folder / "job.jsonl", on_event)
    run_job(OfflinePlanner(), instruction, robot, log, operator)
    recorder.save(cell)
    cell.close()


def _outline(story: Story, now: float, image: np.ndarray, camera: Camera) -> np.ndarray:
    done = story.done(now)
    seen_at, seen = last_seen(done)
    return draw_parts(image, camera, seen_at, seen, follow(done), now)


def film(folder: Path, view: str, video: Path) -> tuple[str, list]:
    """Save a job as seen by one camera. Returns the view, and what to draw on it over time."""
    recording = Recording(folder)
    cell = recording.settings.build()
    story = Story(cell, recording, read_log(folder / "job.jsonl"))
    choice, painter = Choice(main=view, small=()), Painter(cell, HEIGHT)
    writer = imageio.get_writer(video, fps=FPS, codec="libx264", macro_block_size=4,
                                output_params=["-crf", CRF, "-preset", "slow", "-movflags",
                                               "+faststart"])
    thoughts: list = []
    for number in range(int((story.end - story.start) * FPS) + 1):
        now = story.start + number / FPS
        cell.show(now, recording.at(now), recording.lids_at(now))
        writer.append_data(painter.picture(choice, partial(_outline, story, now)))
        if number % (FPS // THOUGHTS_PER_SECOND) == 0:
            drawn = story.thoughts(now, painter.camera(choice))
            if drawn != (thoughts[-1][1] if thoughts else None):
                thoughts.append([round(now - story.start, 2), drawn])
    writer.close()
    cell.close()
    return view, thoughts


def tell(folder: Path, out: Path) -> dict:
    """Everything the page shows about a job, apart from the videos. Copies the close-ups."""
    recording, events = Recording(folder), read_log(folder / "job.jsonl")
    start, end = float(recording.times[0]), float(recording.times[-1])
    steps: list[dict] = []
    moments = []
    for number in range(1, len(events) + 1):
        event = events[number - 1]
        board = asdict(follow(events[:number]))
        shown = []
        for step in board.pop("steps"):
            if step["image"]:
                image = step["image"].replace("/", "_").replace(".png", ".jpg")
                if not (out / image).exists():
                    Image.open(folder / step["image"]).convert("RGB").resize((240, 240)).save(
                        out / image, quality=85)
                step["image"] = image
            if step not in steps:
                steps.append(step)
            shown.append(steps.index(step))
        at = min(event["time"] + event.get("seconds", 0.0), end)
        # Both numbers are rounded, so together they can come out just after the next step.
        begins = [e["time"] for e in events[number:]]
        at = max(min([at, *begins]), start)
        moments.append({"time": round(at - start, 2), "steps": shown, "board": board})
    running = [{"from": round(e["time"] - start, 2),
                "to": round(e["time"] - start + e["seconds"], 2), "tool": e["tool"],
                "text": doing(follow(events[:number]), e["tool"], e["args"])}
               for number, e in enumerate(events) if e["kind"] == "tool" and e["seconds"] > 0]
    return {"instruction": events[0]["instruction"], "planner": events[0]["planner"],
            "seed": recording.settings.seed, "seconds": round(end - start, 2), "steps": steps,
            "started": start, "moments": moments, "running": running,
            "changes": [e["instruction"] for e in events if e["kind"] == "change"]}


def share(jobs: list[Path], out: Path, workers: int = 4) -> Path:
    """Make the page for some saved jobs. Returns its address on this computer."""
    out.mkdir(parents=True, exist_ok=True)
    pages, work = [], []
    for number, folder in enumerate(jobs, start=1):
        place = out / f"job{number}"
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir()
        pages.append({"folder": place.name, **tell(folder, place), "thoughts": {}})
        work += [(folder, view, place / f"{view}.mp4") for view in LABELS]
    # Each view is filmed by a process of its own, because OpenGL is not made to be shared.
    with multiprocessing.get_context("spawn").Pool(workers) as pool:
        for (_, _, video), (view, thoughts) in zip(work, pool.starmap(film, work, 1)):
            next(p for p in pages if p["folder"] == video.parent.name)["thoughts"][view] = thoughts
    views = [{"view": v, "label": label, "wide": v in ORBITS} for v, label in LABELS.items()]
    data = json.dumps({"views": views, "jobs": pages}, separators=(",", ":"))
    (out / "data.js").write_text(f"const DATA = {data};\n")
    shutil.copy(WEB / "style.css", out / "style.css")
    shutil.copy(WEB / "replay.js", out / "replay.js")
    shutil.copy(WEB / "replay.html", out / "index.html")
    return out / "index.html"


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m workcell.share", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jobs", nargs="*", help="names of saved jobs (default: the examples)")
    parser.add_argument("--from", dest="folder", type=Path, default=Path("outputs/jobs"),
                        help="the folder with the saved jobs")
    parser.add_argument("--out", type=Path, default=Path("docs/replay"))
    args = parser.parse_args(arguments)
    if args.jobs:
        jobs = [args.folder / name for name in args.jobs]
        for job in jobs:
            if not (job / "motion.npz").exists():
                parser.error(f"{job} is not a job with recorded motion")
    else:
        jobs = [Path("outputs/examples") / f"example{i}" for i in range(1, len(EXAMPLES) + 1)]
        for job, example in zip(jobs, EXAMPLES):
            instruction, settings, change = example
            print(f"running: {instruction}", flush=True)
            record(instruction, settings, job, change)
    print("filming every angle, which takes a few minutes", flush=True)
    page = share(jobs, args.out)
    size = sum(f.stat().st_size for f in args.out.rglob("*") if f.is_file()) / 1e6
    print(f"Open {page} ({size:.0f} MB in all)")


if __name__ == "__main__":
    main()
