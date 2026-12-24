"""Turns the event log of a job into what the dashboard shows (TASKS.md 4.2).

Works from the log alone, so a running job and a replayed one look the same. The log holds only
what the robot saw and did, so nothing here knows whether the robot was right.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

import cv2
import numpy as np

from workcell.layout import BELT_TOP, PART_HALF_HEIGHT
from workcell.perception import BELT_END, Camera

OUTLINES = {"todo": (255, 255, 255), "good": (90, 230, 120), "damaged": (255, 90, 80)}


@dataclass(frozen=True)
class Step:
    """One line in the list of steps on the page."""

    number: int
    time: float
    mark: str  # "ok", "failed", "recovered", "blocked", "fault", "thinking"
    # or "stopped"
    text: str
    image: str | None = None  # a close-up, relative to the log's folder
    detail: str = ""
    why: str = ""  # the planner's reason, and what an inspection saw
    kind: str = ""  # the tool, or the kind of event
    damaged: bool = False
    tries: int = 1  # how often this failed in a row


@dataclass
class Board:
    """Everything worth showing about a job so far."""

    instruction: str = ""
    planner: str = ""
    state: str = "running"  # running, done, unfinished, refused or stopped
    summary: str = ""
    started: float = 0.0  # simulated time
    seconds: float = 0.0  # simulated, since then
    steps: list[Step] = field(default_factory=list)
    parts: dict[str, dict] = field(default_factory=dict)
    placed: int = 0
    damaged: int = 0
    recovered: int = 0
    blocked: int = 0  # motions that the safety shield refused
    held: str | None = None  # the part in the cup
    check: dict | None = None  # the job against the truth, see `accuracy.check_job`

    @property
    def per_minute(self) -> float | None:
        return 60 * self.placed / self.seconds if self.placed and self.seconds else None


def read_log(path: Path) -> list[dict]:
    """The events of a saved job. A last line that was cut off is left out."""
    events = []
    for line in path.read_text().splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            break
    return events


def follow(events: Iterable[dict]) -> Board:
    """Work out the state of a job from its events."""
    board = Board()
    failed: set[tuple[str, str | None]] = set()  # (tool, part) that went wrong before
    for event in events:
        kind, before = event["kind"], board.seconds
        board.seconds = round(event["time"] + event.get("seconds", 0.0) - board.started, 2)
        if kind == "instruction":
            board.started, board.seconds = event["time"], 0.0
            board.instruction, board.planner = event["instruction"], event["planner"]
            continue
        if kind == "end":
            board.state = ("refused" if board.state == "refused" else
                           "stopped" if event.get("problem") == "stopped" else
                           "done" if event["ok"] else "unfinished")
            board.summary = event["summary"]
            if event.get("held"):
                board.held = event["held"]
                if board.held in board.parts:
                    board.parts[board.held]["now"] = "in the cup"
            if board.state == "stopped":
                board.steps.append(Step(event["step"], event["time"], "stopped", "Stopped",
                                        detail=event["summary"], why="Someone pressed Stop.",
                                        kind="end"))
            continue
        if kind == "check":
            board.check = event["found"]
            board.seconds = before
            continue
        if kind == "change":
            for row in board.parts.values():
                if event["ok"] and row["now"].startswith("left"):
                    row["now"] = "waiting"
            board.steps.append(Step(
                event["step"], event["time"], "ok" if event["ok"] else "failed",
                "New instruction" if event["ok"] else "Did not change the job",
                detail=event["instruction"] if event["ok"] else event["problem"],
                why="Now: " + "; ".join(event["plan"]) + "." if event.get("plan") else
                "You gave this instruction during the job.", kind=kind))
            continue
        if kind == "fault":
            board.steps.append(Step(event["step"], event["time"], "fault",
                                    f"Chaos: {_fault(event)}", kind=kind,
                                    why="The robot is not told."))
            continue
        if kind == "planner":
            board.planner = event["planner"]
            board.steps.append(Step(event["step"], event["time"], "ok",
                                    "The free planner took over", kind=kind,
                                    why=f"{event['why'][0].upper()}{event['why'][1:]}."))
            continue
        mark = "thinking"
        if kind == "tool":
            tool, given, result = event["tool"], event["args"], event["result"]
            part = given.get("part_id", board.held if tool in ("place", "put_back") else None)
            mark = "ok" if result["ok"] else "failed"
            if result.get("error") in ("unsafe", "part_in_the_way"):
                mark = "blocked"
                board.blocked += 1
            if not result["ok"]:
                failed.add((tool, part))
            elif (tool, part) in failed:
                failed.discard((tool, part))
                board.recovered += 1
                mark = "recovered"
            _update_parts(board, tool, given, result, part)
            if tool == "report" and given.get("refused"):
                board.state = "refused"
            if tool == "wait" or tool == "look" and any(s.kind == "look" for s in board.steps):
                continue  # it looks all the time: only the first is worth a line
            text, detail = _tell(event, board, part)
            seen = result.get("reason", "") if tool == "inspect" else ""
            why = " ".join(filter(None, [event.get("why"), seen and "The wrist camera saw: "
                                         f"{seen.replace('mm2', 'mm²')}."]))
            step = Step(event["step"], event["time"], mark, text, event.get("image"),
                        detail, why, tool, bool(result.get("defect")))
            last = board.steps[-1] if board.steps else None
            if last and mark == "failed" and (last.mark, last.text, last.detail) == (
                    mark, text, detail):  # one line for the same failure again
                step = replace(step, number=last.number, time=last.time, tries=last.tries + 1)
                board.steps.pop()
            board.steps.append(step)
        elif event["seconds"] >= 0.1:
            board.steps.append(Step(event["step"], event["time"], mark,
                                    f"Thought for {event['seconds']:.1f} s", kind=kind))
    # A fault during a step is in the log before that step, which is added when it ends.
    board.steps.sort(key=lambda step: step.time)
    return board


def _fault(event: dict) -> str:
    return {
        "slip": "the part slips off the cup", "knocked": "a part is knocked off the table",
        "blocked": f"the lid of {event.get('bin')} closes",
        "unclear": f"the overhead picture is {event.get('how')}",
        "bumped": "someone bumps the overhead camera", "belt": "the belt changes speed",
    }[event["fault"]]


def _update_parts(board: Board, tool: str, given: dict, result: dict, part: str | None) -> None:
    """Note what a tool did to the parts."""
    if tool == "look" and result["ok"]:
        for seen in result["parts"]:
            board.parts.setdefault(seen["id"], {
                "part": seen["id"], "color": seen["color"], "shape": seen["shape"],
                "damage": "not checked", "now": "waiting"})
    row = board.parts.get(part or "")
    if tool == "inspect" and result["ok"] and row:
        row["damage"] = result["type"] if result["defect"] else "none"
        board.damaged += bool(result["defect"])
    if tool == "pick" and result["ok"]:
        board.held = part
        if row:
            row["now"] = "in the cup"
    if tool == "place":
        if result["ok"]:
            board.placed += 1
        if result.get("error") == "bin_blocked":
            return
        if row:
            row["now"] = f"bin {given['bin']}" if result["ok"] else (
                f"bin {result['fell_into']}" if "fell_into" in result else "lost")
        board.held = None
    if tool == "put_back":
        if row:
            row["now"] = "waiting" if result["ok"] else row["now"]
        if result["ok"]:
            board.held = None
    if tool == "skip" and result["ok"] and row:
        row["now"] = f"left ({given['reason']})"


ERRORS = {
    "unsafe": "The safety shield refused this motion.",
    "too_late": "It had already passed. It will stop at the end of the belt.",
    "nothing_there": "The cup did not touch a part.",
    "other_shape": "From close by, it has the other shape. The robot now knows better.",
    "part_in_the_way": "Another part is in the way.",
    "unknown_part": "The robot does not know this part.",
    "not_seen": "The part had moved.",
    "unreachable": "The arm cannot reach that spot.",
    "no_answer": "There was no answer in time.",
    "bin_blocked": "The bin's lid is closed.",
    "wrong_bin": "The part slipped and fell into another bin.",
    "dropped": "The part came off the cup on the way.",
    "camera_unclear": "The overhead picture was blurred or noisy.",
    "no_room": "There is no free spot on the table.",
}
DOING = {"look": "Looking over the cell", "inspect": "Checking {part}",
         "pick": "Picking up {part}", "place": "Placing in {bin}", "skip": "Leaving {part}",
         "wait": "Waiting for the belt", "home": "Moving the arm aside", "report": "Finishing",
         "ask": "Waiting for your answer", "put_back": "Putting the part down on the table"}
DONE = {"look": "Looked over the cell", "inspect": "Checked {part}", "pick": "Picked up {part}",
        "place": "Placed in {bin}", "skip": "Left {part}", "wait": "Waited",
        "home": "Moved the arm aside", "report": "Finished",
        "put_back": "Put {part} back on the table"}
FAILED = {"look": "Could not look", "inspect": "Could not check {part}",
          "pick": "Could not pick up {part}", "place": "Could not place it in {bin}",
          "skip": "Could not leave {part}", "home": "Could not move aside",
          "ask": "Asked a question", "put_back": "Could not put the part down"}


def _fill(phrase: str, board: Board, given: dict, part: str | None) -> str:
    row = board.parts.get(part or "")
    name = f"{part}, {row['color']} {row['shape']}" if row else part or "a part"
    bin_name = "Reject" if given.get("bin") == "reject" else given.get("bin", "a bin")
    return phrase.format(part=name, bin=bin_name)


def doing(board: Board, tool: str, given: dict) -> str:
    """What the robot is doing now, in words."""
    return _fill(DOING.get(tool, tool), board, given, given.get("part_id"))


def _tell(event: dict, board: Board, part: str | None) -> tuple[str, str]:
    """A finished step in words, and a detail about it."""
    tool, given, result = event["tool"], event["args"], event["result"]
    if not result["ok"]:
        return (_fill(FAILED.get(tool, f"{tool} failed"), board, given, part),
                f"The safety shield refused this: {result['message']}."
                if result["error"] in ("unsafe", "part_in_the_way") and "message" in result else
                ERRORS.get(result["error"], result.get("message", result["error"])))
    if tool == "ask":
        return f"You answered: {result['answer']}", given["question"]
    if tool == "report":
        return "Refused" if given.get("refused") else "Finished", given.get("summary", "")
    if tool == "inspect":
        sure = f"{result['confidence']:.0%} sure"
        if result["defect"]:
            found = f"{result['type'].capitalize()} found on {{part}}"
            return _fill(found, board, given, part), f"Damaged, {sure}"
        return _fill(DONE[tool], board, given, part), f"No damage, {sure}"
    return (_fill(DONE.get(tool, tool), board, given, part),
            given["reason"].capitalize() if tool == "skip" else "")


def describe(event: dict) -> str | None:
    """One line about a step, or None for steps not worth showing."""
    if event["kind"] == "thinking":
        return f"(thought for {event['seconds']:.1f} s)" if event["seconds"] >= 0.1 else None
    if event["kind"] == "fault":
        return f"CHAOS: {_fault(event)}"
    if event["kind"] != "tool" or event["tool"] in ("look", "wait"):
        return None
    tool, given, result = event["tool"], event["args"], event["result"]
    if tool == "report":
        return result.get("message") or f"report: {given.get('summary', '')}"
    text = f"{tool} {' '.join(str(v) for v in given.values())}".strip()
    if not result["ok"]:
        return f"{text}: failed, {result['error']}"
    if tool == "inspect":
        found = f"{result['type']} ({result['confidence']:.0%})" if result["defect"] else "good"
        return f"{text}, {result['color']} {result['shape']}: {found}"
    if tool == "pick":
        return f"{text}, {result['color']} {result['shape']}"
    return text


def where_now(part: dict, seen_at: float, now: float) -> tuple[float, float, float]:
    """The center of a part from the latest look, if it kept moving with the belt."""
    y = part["y"]
    if part["speed"]:
        y = min(y + part["speed"] * (now - seen_at), max(y, BELT_END))
    return part["x"], y, (BELT_TOP if part["on_belt"] else 0.0) + PART_HALF_HEIGHT


def last_seen(events: Iterable[dict]) -> tuple[float, list[dict]]:
    """The time and parts of the latest look, without the parts picked up since."""
    time, parts = 0.0, []
    for event in events:
        if event["kind"] != "tool" or not event["result"]["ok"]:
            continue
        if event["tool"] == "look":
            time, parts = event["time"] + event["seconds"], event["result"]["parts"]
        elif event["tool"] == "pick":
            parts = [p for p in parts if p["id"] != event["args"]["part_id"]]
    return time, parts


def draw_parts(image: np.ndarray, camera: Camera, seen_at: float, parts: list[dict],
               board: Board, now: float) -> np.ndarray:
    """Outline what the robot believes is there on an overhead image."""
    image = image.copy()
    for part in parts:
        x, y, z = where_now(part, seen_at, now)
        half = 0.032
        corners = [(x + dx, y + dy, z) for dx in (-half, half) for dy in (-half, half)]
        pixels = camera.to_pixels(np.array(corners))
        (left, top), (right, bottom) = pixels.min(axis=0), pixels.max(axis=0)
        damage = board.parts.get(part["id"], {}).get("damage", "not checked")
        color = OUTLINES[{"not checked": "todo", "none": "good"}.get(damage, "damaged")]
        cv2.rectangle(image, (int(left), int(top)), (int(right), int(bottom)), color, 2,
                      cv2.LINE_AA)
        label = part["id"] + ("" if damage in ("not checked", "none") else f" {damage}")
        place = (int(left), int(top) - 5)
        cv2.putText(image, label, place, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(image, label, place, cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    return image
