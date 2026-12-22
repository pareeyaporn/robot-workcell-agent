"""Turns the event log of a job into what the dashboard shows (TASKS.md 4.2).

Works from the log alone, so a running job and a replayed one look the same. The log holds only
what the robot saw and did, so nothing here knows whether the robot was right.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from workcell.layout import BELT_TOP, PART_HALF_HEIGHT
from workcell.perception import BELT_END, Camera

OUTLINES = {"todo": (255, 255, 255), "good": (90, 230, 120), "damaged": (255, 90, 80)}


@dataclass(frozen=True)
class Step:
    number: int
    time: float
    mark: str  # "ok", "failed", "recovered", "blocked", "thinking" or "stopped"
    text: str
    image: str | None = None  # a close-up, relative to the log's folder


@dataclass
class Board:
    """Everything worth showing about a job so far."""

    instruction: str = ""
    planner: str = ""
    state: str = "running"  # running, done, unfinished, refused or stopped
    summary: str = ""
    seconds: float = 0.0  # simulated
    steps: list[Step] = field(default_factory=list)
    parts: dict[str, dict] = field(default_factory=dict)
    placed: int = 0
    damaged: int = 0
    recovered: int = 0
    blocked: int = 0  # motions that the safety shield refused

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
    started = 0.0
    held: str | None = None
    failed: set[tuple[str, str | None]] = set()  # (tool, part) that went wrong before
    for event in events:
        kind = event["kind"]
        board.seconds = round(event["time"] + event.get("seconds", 0.0) - started, 2)
        if kind == "instruction":
            started, board.seconds = event["time"], 0.0
            board.instruction, board.planner = event["instruction"], event["planner"]
            continue
        if kind == "end":
            board.state = ("refused" if board.state == "refused" else
                           "stopped" if event.get("problem") == "stopped" else
                           "done" if event["ok"] else "unfinished")
            board.summary = event["summary"]
            if board.state == "stopped":
                board.steps.append(Step(event["step"], event["time"], "stopped", event["summary"]))
            continue
        mark = "thinking"
        if kind == "tool":
            tool, given, result = event["tool"], event["args"], event["result"]
            part = given.get("part_id", held if tool == "place" else None)
            mark = "ok" if result["ok"] else "failed"
            if result.get("error") == "unsafe":
                mark = "blocked"
                board.blocked += 1
            if not result["ok"]:
                failed.add((tool, part))
            elif (tool, part) in failed:
                failed.discard((tool, part))
                board.recovered += 1
                mark = "recovered"
            held = _update_parts(board, tool, given, result, part, held)
            if tool == "report" and given.get("refused"):
                board.state = "refused"
        text = describe(event)
        if text:
            board.steps.append(Step(event["step"], event["time"], mark, text, event.get("image")))
    return board


def _update_parts(board: Board, tool: str, given: dict, result: dict, part: str | None,
                  held: str | None) -> str | None:
    """Note what a tool did to the parts. Returns the part that is held now."""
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
        held = part
        if row:
            row["now"] = "in the cup"
    if tool == "place":
        if result["ok"]:
            board.placed += 1
        if row:
            row["now"] = f"bin {given['bin']}" if result["ok"] else "lost"
        held = None
    if tool == "skip" and result["ok"] and row:
        row["now"] = f"left ({given['reason']})"
    return held


def describe(event: dict) -> str | None:
    """One line about a step, or None for steps not worth showing."""
    if event["kind"] == "thinking":
        return f"(thought for {event['seconds']:.1f} s)" if event["seconds"] >= 0.1 else None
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
        y = part["y"]
        if part["speed"]:
            y = min(y + part["speed"] * (now - seen_at), max(y, BELT_END))
        z = (BELT_TOP if part["on_belt"] else 0.0) + PART_HALF_HEIGHT
        half = 0.032
        corners = [(part["x"] + dx, y + dy, z) for dx in (-half, half) for dy in (-half, half)]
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
