"""Scores inspection and planning against the truth (TASKS.md 2.2, 2.3; the full benchmark is 4.1).

python -m workcell.bench inspection                 200 close-ups, simple image check
python -m workcell.bench instructions               10 instructions, offline planner
python -m workcell.bench instructions --ai          the same with the AI planner (costs money)

Like the tests, this reads the simulator's true state, but only to check the results: nothing
true reaches the planner, the inspector or the robot.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from workcell.inspection import InspectionError, Verdict, check_close_up
from workcell.log import EventLog
from workcell.offline_planner import OfflinePlanner
from workcell.scene import Part, Workcell
from workcell.skills import Robot
from workcell.tools import JobResult, run_job

# US dollars per million tokens: input, output, cache read, cache write.
PRICES = {
    "claude-opus-5-6": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-6": (2.0, 10.0, 0.10, 2.5),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
}


def cost(model: str, tokens: dict) -> float:
    """What the tokens cost. A model without a known price counts as the most expensive one."""
    prices = PRICES.get(model, max(PRICES.values()))
    kinds = ("input", "output", "cache_read", "cache_write")
    return sum(tokens.get(k, 0) * p for k, p in zip(kinds, prices)) / 1e6


# --- inspection -----------------------------------------------------------------------


@dataclass(frozen=True)
class CloseUp:
    image: np.ndarray
    part: Part
    seed: int
    moving: bool


def take_close_ups(seeds, belt: bool = False) -> list[CloseUp]:
    """Let the robot photograph every part of some scenes: 10 on the table, or 4 on the belt."""
    taken = []
    for seed in seeds:
        cell = Workcell(seed, 8 if belt else 10, belt=belt, varied=True)
        robot = Robot(cell, inspector=lambda image: Verdict(False, "none", 0.0, ""))
        done: set[str] = set()
        while cell.time < 70 and len(done) < (4 if belt else 10):
            parts = [p for p in robot.look().details["parts"]
                     if p["id"] not in done and (p["speed"] > 0 or not belt)]
            if not parts:
                robot.wait(1.0)
            for part in parts:
                done.add(part["id"])
                if not robot.inspect(part["id"]).ok:
                    continue
                x, y = robot.position_of(part["id"])
                name = min(cell.truth_parts, key=lambda n: np.hypot(
                    cell.truth_position(n)[0] - x, cell.truth_position(n)[1] - y))
                assert robot.close_up is not None
                taken.append(CloseUp(robot.close_up, cell.truth_parts[name], seed, belt))
        cell.close()
    return taken


def score_inspector(inspector, close_ups: list[CloseUp], stop: Callable[[], bool] = lambda: False
                    ) -> dict:
    """Precision and recall for finding damage, and how often the type is right."""
    count: Counter = Counter()
    mistakes = []
    for close_up in close_ups:
        if stop():
            break
        true = close_up.part.defect
        try:
            verdict = inspector(close_up.image)
        except InspectionError as error:
            count["no_verdict"] += 1
            mistakes.append({"seed": close_up.seed, "part": close_up.part.name,
                             "error": str(error)})
            continue
        count["checked"] += 1
        count["found" if true and verdict.defect else "missed" if true else
              "false_alarm" if verdict.defect else "passed"] += 1
        count["type_right"] += bool(true and verdict.type == true)
        if bool(true) != verdict.defect:
            mistakes.append({"seed": close_up.seed, "part": close_up.part.name, "true": true,
                             "verdict": asdict(verdict)})
    found, wrong, missed = count["found"], count["false_alarm"], count["missed"]
    return {
        "close_ups": count["checked"], "damaged": found + missed, "found": found,
        "missed": missed, "false_alarms": wrong, "no_verdict": count["no_verdict"],
        "type_right": count["type_right"],
        "precision": round(found / max(found + wrong, 1), 4),
        "recall": round(found / max(found + missed, 1), 4), "mistakes": mistakes,
    }


# --- instructions ---------------------------------------------------------------------


@dataclass(frozen=True)
class Instruction:
    text: str
    tier: int
    goal: Callable[[Part], str | None]  # the bin each part belongs in, or None to stay
    limits: tuple[tuple[str, int], ...] = ()  # at most this many parts of a color


INSTRUCTIONS = [
    Instruction("put the red parts in bin A", 1, lambda p: "A" if p.color == "red" else None),
    Instruction("move all the cubes to bin B", 1, lambda p: "B" if p.shape == "cube" else None),
    Instruction("put every blue cylinder in the reject bin", 1,
                lambda p: "reject" if (p.color, p.shape) == ("blue", "cylinder") else None),
    Instruction("green parts go to B and blue parts go to A", 1,
                lambda p: {"green": "B", "blue": "A"}.get(p.color)),
    Instruction("good parts to A, damaged parts to reject", 2,
                lambda p: "reject" if p.defect else "A"),
    Instruction("good red parts go to bin A, anything damaged goes to reject", 2,
                lambda p: "reject" if p.defect else "A" if p.color == "red" else None),
    Instruction("good blue circles to B, damaged anything to reject, leave green parts", 2,
                lambda p: None if p.color == "green" else "reject" if p.defect
                else "B" if (p.color, p.shape) == ("blue", "cylinder") else None),
    Instruction("inspect everything; the damaged cubes go to reject and the rest stays here", 2,
                lambda p: "reject" if p.defect and p.shape == "cube" else None),
    Instruction("move two red parts to A, then all blue ones to B", 3,
                lambda p: {"red": "A", "blue": "B"}.get(p.color), (("red", 2),)),
    Instruction("put one green part in B, then three blue parts in A", 3,
                lambda p: {"green": "B", "blue": "A"}.get(p.color), (("green", 1), ("blue", 3))),
]


def check(cell: Workcell, instruction: Instruction) -> list[str]:
    """What is wrong with where the parts ended up. Empty if the job was done right."""
    problems = []
    limits = dict(instruction.limits)
    for color, limit in limits.items():
        parts = [n for n, p in cell.truth_parts.items() if p.color == color]
        moved = [n for n in parts if cell.truth_bin_of(n) is not None]
        if len(moved) != min(limit, len(parts)):
            problems.append(f"{len(moved)} {color} parts moved, not {min(limit, len(parts))}")
    for name, part in cell.truth_parts.items():
        goal, bin_name = instruction.goal(part), cell.truth_bin_of(name)
        if bin_name != goal and not (part.color in limits and bin_name is None):
            problems.append(f"{part.color} {part.shape} ({part.defect or 'good'}) is in "
                            f"{bin_name or 'no bin'}, not {goal or 'where it was'}")
    return problems


def run_instruction(planner, instruction: Instruction, seed: int, log: EventLog | None = None,
                    inspector=check_close_up) -> tuple[JobResult, list[str]]:
    cell = Workcell(seed, 8, varied=True)
    try:
        result = run_job(planner, instruction.text, Robot(cell, inspector=inspector), log)
        return result, check(cell, instruction)
    finally:
        cell.close()


# --- command line ---------------------------------------------------------------------


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m workcell.bench", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["inspection", "instructions"])
    parser.add_argument("--ai", action="store_true",
                        help="use the AI model. Calls are billed to your account")
    parser.add_argument("--budget", type=float, default=2.0, metavar="DOLLARS",
                        help="with --ai: start nothing new after spending this much (default 2)")
    parser.add_argument("--count", type=int, help="fewer close-ups or instructions, for a trial")
    parser.add_argument("--seed", type=int, default=5000, help="the first seed")
    parser.add_argument("--out", type=Path, default=Path("outputs/bench"))
    args = parser.parse_args(arguments)
    args.out.mkdir(parents=True, exist_ok=True)
    kind = "ai" if args.ai else "offline"
    report: dict = {"what": args.what, "kind": kind, "first_seed": args.seed}

    if args.what == "inspection":
        inspector: Any = check_close_up
        if args.ai:
            from workcell.ai import AIInspector
            inspector = AIInspector()
        count = args.count or 200
        close_ups = take_close_ups(range(args.seed, args.seed + -(-count // 10)))[:count]

        def spent():
            return cost(inspector.model, inspector.tokens) if args.ai else 0.0

        report |= score_inspector(inspector, close_ups, stop=lambda: spent() >= args.budget)
        report["model"] = getattr(inspector, "model", None)
        print(f"{report['close_ups']} close-ups, {report['damaged']} damaged: precision "
              f"{report['precision']:.1%}, recall {report['recall']:.1%}, type right for "
              f"{report['type_right']} of {report['found']}")
        passed = True
    else:
        planner: Any = OfflinePlanner()
        if args.ai:
            from workcell.ai_planner import AIPlanner
            planner = AIPlanner()
        jobs, total = [], 0.0

        def spent():
            return total

        for i, instruction in enumerate(INSTRUCTIONS[:args.count]):
            if spent() >= args.budget:
                print(f"stopped: the budget of ${args.budget:.2f} is spent")
                break
            seed = args.seed + i
            log = EventLog(args.out / f"{kind}_{i + 1:02}.jsonl")
            result, problems = run_instruction(planner, instruction, seed, log)
            total += cost(planner.model, result.tokens) if args.ai else 0.0
            jobs.append({"instruction": instruction.text, "tier": instruction.tier, "seed": seed,
                         "right": not problems, "problems": problems, **asdict(result)})
            print(f"{'ok  ' if not problems else 'FAIL'} {instruction.text}\n     {result.summary}"
                  + "".join(f"\n     - {p}" for p in problems), flush=True)
        report |= {"right": sum(j["right"] for j in jobs), "jobs": jobs,
                   "model": getattr(planner, "model", None)}
        print(f"{report['right']} of {len(jobs)} instructions carried out correctly")
        passed = report["right"] == len(jobs)
    if args.ai:
        report["cost_dollars"] = round(spent(), 4)
        print(f"cost: ${spent():.2f} ({report['model']})")
    path = args.out / f"{args.what}_{kind}.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"saved {path}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
