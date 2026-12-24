"""Belt stress test: how the robot keeps up when parts arrive faster (TASKS.md 4.1).

Decision 3 of the plan sets the normal pace at one part every 15 seconds. This does the same job
in the same scenes at faster and faster rates, with the free planner. All parts that can be are
on the belt, and each one has to be checked for damage before it is moved.

    python -m workcell.stress --jobs 8          writes outputs/stress/belt_stress.json
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from workcell.benchmark import Task
from workcell.offline_planner import OfflinePlanner
from workcell.run_benchmark import run_task

SEEDS = list(range(33000, 33012))  # only for this test
RATES: tuple[tuple[float, float], ...] = (  # belt speed in m/s, seconds between parts
    (0.05, 15.0), (0.05, 10.0), (0.05, 7.0), (0.05, 5.0), (0.08, 5.0), (0.08, 2.0))
TEXT = "damaged parts to reject, good parts to A"
GOAL = "damaged -> reject; any -> A"


def _work(seed: int, speed: float, interval: float, folder: Path) -> dict:
    task = Task(seed, 4, TEXT, GOAL, seed, belt_speed=speed, spawn_interval=interval)
    job = run_task(task, OfflinePlanner(), 0.0, folder)
    return {"belt_speed": speed, "seconds_between_parts": interval, **{key: job[key] for key in (
        "seed", "right", "problems", "to_move", "moved_right", "safety", "steps", "seconds",
        "summary")}}


def summarize(jobs: list[dict]) -> list[dict]:
    """One row for each arrival rate."""
    rows = []
    for speed, interval in RATES:
        those = [j for j in jobs if (j["belt_speed"], j["seconds_between_parts"])
                 == (speed, interval)]
        parts = sum(j["to_move"] for j in those)
        moved = sum(j["moved_right"] for j in those)
        rows.append({"belt_speed": speed, "seconds_between_parts": interval,
                     "jobs": len(those), "jobs_right": sum(j["right"] for j in those),
                     "parts": parts, "parts_right": moved,
                     "seconds_per_part": round(sum(j["seconds"] for j in those) / max(moved, 1),
                                               1)})
    return rows


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workcell.stress", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jobs", type=int, default=1, help="how many to run at a time")
    parser.add_argument("--scenes", type=int, default=len(SEEDS), help="fewer, for a trial")
    parser.add_argument("--out", type=Path, default=Path("outputs/stress"))
    args = parser.parse_args(arguments)
    work = []
    with ProcessPoolExecutor(args.jobs, multiprocessing.get_context("spawn")) as pool:
        for speed, interval in RATES:
            folder = args.out / f"{speed:g}_{interval:g}"
            folder.mkdir(parents=True, exist_ok=True)
            work += [pool.submit(_work, seed, speed, interval, folder)
                     for seed in SEEDS[:args.scenes]]
        jobs = [future.result() for future in work]
    report: dict = {"what": "belt stress test", "planner": "offline", "instruction": TEXT,
              "rates": summarize(jobs), "jobs": jobs}
    path = args.out / "belt_stress.json"
    path.write_text(json.dumps(report, indent=1) + "\n")
    for row in report["rates"]:
        print(f"every {row['seconds_between_parts']:g} s at {row['belt_speed']:g} m/s: "
              f"{row['jobs_right']} of {row['jobs']} jobs right, {row['parts_right']} of "
              f"{row['parts']} parts, {row['seconds_per_part']} s per part")
    for job in jobs:
        for problem in job["problems"]:
            print(f"- every {job['seconds_between_parts']:g} s, seed {job['seed']}: {problem}")
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
