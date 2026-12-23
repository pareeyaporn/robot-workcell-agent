"""Instructions that you saved to run again with one click."""

from __future__ import annotations

import json
from pathlib import Path

MOST = 12


class Routines:
    """A short list in a file, newest first. The file is only read when the server starts."""

    def __init__(self, path: Path):
        self._path = path
        self.all: list[dict] = []
        if path.exists():
            try:
                self.all = [{"text": str(r["text"]), "ai": r["ai"] is True}
                            for r in json.loads(path.read_text())][:MOST]
            except (ValueError, KeyError, TypeError):  # damaged: keep it, and start a new list
                path.replace(path.with_suffix(".unreadable.json"))

    def save(self, text: str, ai: bool) -> None:
        others = [r for r in self.all if r["text"] != text]
        if len(others) >= MOST:
            raise ValueError(f"there is room for {MOST} routines. Remove one first")
        self._write([{"text": text, "ai": ai}, *others])

    def forget(self, text: str) -> None:
        self._write([r for r in self.all if r["text"] != text])

    def _write(self, routines: list[dict]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        draft = self._path.with_suffix(".tmp")
        draft.write_text(json.dumps(routines, indent=2) + "\n")
        draft.replace(self._path)
        self.all = routines
