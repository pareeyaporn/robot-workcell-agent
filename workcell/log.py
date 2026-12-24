"""Event log: one JSON line per step (TASKS.md 2.3).

Each line has the simulated `time`, a `kind` ("instruction", "tool", "thinking" or "end")
and what belongs to it: the tool, its arguments and result, or how long the AI took. Close-ups
are saved as images beside the log, and the line gives their file name.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


class EventLog:
    """Keeps every event in `events`, and writes them to a file if given a path."""

    def __init__(self, path: Path | None = None, on_event: Callable[[dict], None] | None = None,
                 on_start: Callable[[str, dict], None] | None = None) -> None:
        self.events: list[dict] = []
        self.path = path
        self._on_event = on_event
        self._on_start = on_start  # called with a tool and its arguments before it runs
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")

    def starting(self, tool: str, arguments: dict) -> None:
        """Tell whoever is watching that a tool is about to run."""
        if self._on_start:
            self._on_start(tool, arguments)

    def add(self, kind: str, time: float, image: np.ndarray | None = None, **details: Any) -> dict:
        """Write down one event, and save its picture if there is one."""
        event = {"step": len(self.events) + 1, "time": round(time, 2), "kind": kind, **details}
        if self.path and image is not None:
            folder = self.path.with_suffix("")
            folder.mkdir(exist_ok=True)
            file = folder / f"step_{event['step']:03}.png"
            Image.fromarray(image).save(file)
            event["image"] = f"{folder.name}/{file.name}"
        self.events.append(event)
        if self.path:
            with self.path.open("a") as lines:
                lines.write(json.dumps(event) + "\n")
        if self._on_event:
            self._on_event(event)
        return event
