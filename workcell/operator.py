"""The person who gave the instruction, while the robot works on it (TASKS.md 3.4).

The dashboard's thread calls `change` and `answer`; the job's thread calls the rest.
"""

from __future__ import annotations

import threading
from collections import deque


class Operator:
    """Carries messages between the person and the running job, which are in different threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._changes: deque[str] = deque()
        self._answer: str | None = None
        self.question: dict | None = None  # {"question", "options", "why"} while one is open

    def change(self, text: str) -> None:
        """Give a new instruction for the job that is running."""
        with self._lock:
            self._changes.append(text)

    def answer(self, text: str) -> None:
        with self._lock:
            if self.question is None:
                raise ValueError("there is no question to answer")
            self._answer = text

    @property
    def has_changed(self) -> bool:
        return bool(self._changes)

    def take_change(self) -> str | None:
        with self._lock:
            return self._changes.popleft() if self._changes else None

    def ask(self, question: str, options: list[str], why: str = "") -> None:
        with self._lock:
            self.question = {"question": question, "options": options, "why": why}
            self._answer = None

    def take_answer(self) -> str | None:
        with self._lock:
            return self._answer

    def close_question(self) -> None:
        with self._lock:
            self.question = self._answer = None
