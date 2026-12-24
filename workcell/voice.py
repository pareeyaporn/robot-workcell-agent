"""Voice input: from a recording to an instruction (TASKS.md 3.3).

Speech becomes text on this computer, for free. Only `Whisper` knows which model does it, so
another one can take its place. What comes out is only a proposal: the page shows it, and nothing
moves until you agree, because a mistake can still make sense.

`python -m workcell.voice` downloads the speech model, once.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

RATE = 16_000  # sound samples per second
SHORTEST, LONGEST = 0.4, 20.0  # seconds
QUIET = 0.003  # loudness below which nobody spoke; the loudest possible is 1
UNSURE = -1.0  # mean log-probability of the words, below which they are mostly guesses
MODEL = "base.en"
REPEATING = 2.2  # how far text can be compressed; more means the model got stuck in a loop
# Words to expect. In noise this helps a lot.
HINT = ("Sort, move, put, inspect. Red, green, blue, good, damaged parts, cubes, cylinders, on the "
        "belt, to bin A, to bin B, to reject.")

VERB = "(?:" + "|".join(
    rf"(?<=\b{verb} )" for verb in ("move", "put", "take", "send", "pick")) + ")"
SOME_PARTS = (r"(?=\s+(?:(?:good|damaged|red|green|blue)\s+)*"
              r"(?:parts?|pieces?|ones|cubes?|cylinders?|circles?|squares?|blocks?)\b)")
AT_END = r"(?=\s*(?:$|[,.;!?]|and\b|then\b))"
# Whisper invents these when it hears only noise.
INVENTED = {"you", "thank you", "thanks", "thanks for watching", "thank you for watching", "bye"}
KINDS = "red|green|blue|parts?|cubes?|cylinders?|circles?|ones|anything|everything"
MISHEARD = [  # what was written, and what was meant
    (r"\b(?:bin|been|bean)\s+(?:be|bee|b)\b", "bin B"),
    (r"\b(?:bin|been|bean)\s+(?:eh|ay|hey|a|8|eight)\b", "bin A"),
    (r"\b(?:binby|binbee)\b", "bin B"),
    (r"\breject\s+(?:been|bean)\b", "reject bin"),
    (r"(?<=\bto )(?:be|bee)\b" + AT_END, "B"),
    (r"(?<=\bin )(?:be|bee)\b" + AT_END, "B"),
    (r"(?<=\bto )(?:eh|ay|hey|8|eight)\b" + AT_END, "A"),
    (r"(?<=\bin )(?:eh|ay|hey|8|eight)\b" + AT_END, "A"),
    (r"\bread\b", "red"),
    (r"\bblew\b", "blue"),
    (r"\bcubs\b", "cubes"),
    (r"\bdefault(?=s?\b)", "defect"),
    # Only before a kind of part and a place: "damage the parts" is a different, unsafe request.
    (rf"\bdamage(?= (?:{KINDS})\b.*\b(?:bin|reject|to [AB])\b)", "damaged"),
    # "good, red parts" would mean all the good parts.
    (rf"\bgood,(?= (?:{KINDS})\b)", "good"),
    (rf"\bdamaged,(?= (?:{KINDS})\b)", "damaged"),
    # "Blue ones to B, damaged parts to reject" sounds like "to be damaged".
    (rf"(?<=\bto )(?:be|bee),?(?= (?:good|damaged) (?:{KINDS})\b[^,;]*\b(?:bin|reject|to [AB])\b)",
     "B,"),
    # "Move to red parts to A" would move every red part.
    (rf"{VERB}(?:to|too)\b{SOME_PARTS}", "two"),
    (rf"{VERB}for\b{SOME_PARTS}", "four"),
]
ANSWERS = {"a": ("a", "eh", "ay", "aye", "hey", "8", "eight"), "b": ("b", "be", "bee"),
           "reject": ("reject",)}


class VoiceError(Exception):
    """Speech cannot be turned into text here. The message says why, and what to do."""


@dataclass(frozen=True)
class Words:
    """What was heard."""

    text: str
    sure: float  # mean log-probability: 0 is certain, below -1 is mostly guessing


class Listener(Protocol):
    """Turns speech into text."""

    def words(self, sound: np.ndarray, hint: str = "") -> Words:
        """What was said. `sound` has `RATE` samples per second, from -1 to 1. `hint` is a sentence
        with words that are likely to come."""


@dataclass
class Heard:
    """What was understood, or in `problem` why nothing was."""
    text: str = ""
    written: str = ""  # before the corrections
    fixes: list[list[str]] = field(default_factory=list)  # [written, meant]
    problem: str = ""


class Whisper:
    """faster-whisper, on this computer. Loads the model when it is first needed."""

    def __init__(self, model: str = MODEL):
        self._name = model
        self._model: Any = None
        self._lock = threading.Lock()  # one recording at a time

    def words(self, sound: np.ndarray, hint: str = "") -> Words:
        with self._lock:
            if self._model is None:
                self._model = self._load()
            found = self._transcribe(sound, hint)
            if hint and any(s.compression_ratio > REPEATING for s in found):
                found = self._transcribe(sound, "")  # it kept repeating the hint
        if not found:
            return Words("", 0.0)
        return Words(" ".join(s.text.strip() for s in found),
                     min(float(s.avg_logprob) for s in found))

    def _transcribe(self, sound: np.ndarray, hint: str) -> list:
        # Without `temperature=0` it tries again and again when it is unsure, for up to 20 s.
        segments, _ = self._model.transcribe(
            sound, language="en", temperature=0.0, vad_filter=True, max_new_tokens=80,
            condition_on_previous_text=False, initial_prompt=hint or None)
        return list(segments)

    def _load(self) -> Any:
        try:
            from faster_whisper import WhisperModel
        except ImportError as missing:
            raise VoiceError("Voice is not installed. Run: pip install -r "
                             "requirements-voice.txt") from missing
        try:
            return WhisperModel(self._name, device="cpu", compute_type="int8",
                                local_files_only=True)
        except Exception as missing:  # its own kinds of errors, depending on what is missing
            raise VoiceError("The speech model is not on this computer yet. Run: python -m "
                             "workcell.voice (about 150 MB, once)") from missing


def decode(text: str) -> np.ndarray:
    """The sound that the page sent: 16-bit samples, as base64."""
    if len(text) > LONGEST * RATE * 2 * 4 / 3 + 4:
        raise ValueError(f"a recording has at most {LONGEST:.0f} seconds")
    data = base64.b64decode(text, validate=True)
    if len(data) % 2:
        raise ValueError("that is not a recording")
    return np.frombuffer(data, "<i2").astype(np.float32) / 32768


def understand(sound: np.ndarray, listener: Listener, options: list[str] | None = None) -> Heard:
    """What was said, with common mishearings corrected. `options` are the answers that the robot
    waits for, if it asked something."""
    if len(sound) < SHORTEST * RATE:
        return Heard(problem="That was too short. Press Talk, speak, then press again.")
    if float(np.sqrt(np.mean(sound ** 2))) < QUIET:
        return Heard(problem="I heard nothing. Is the right microphone on?")
    # Without the hint, "bin B" comes out as "binby" or "Ben B".
    words = listener.words(sound, _hint(options or []))
    # After a very short answer, the model can go on with symbols such as "// // //".
    written = re.sub(r"(?:\s*[^\w\s,.;:!?'%-]+)+", " ", words.text).strip().rstrip(".!? ")
    if not re.search(r"\w", written) or written.lower() in INVENTED:
        return Heard(problem="I heard no words. Please try again.")
    answer = as_answer(written, options or [])
    if answer:
        plain = re.search(rf"\b{answer}\b", written, re.IGNORECASE)  # "bin B" needs no remark
        fixes = [] if plain else [[written, answer]]
        return Heard(answer, written, fixes)
    if words.sure < UNSURE:
        return Heard(written=written, problem="I could not hear that clearly. Please try again.")
    text, fixes = correct(written)
    return Heard(text, written, fixes)


def _hint(options: list[str]) -> str:
    if not options:
        return HINT
    names = [f"bin {option}" if len(option) == 1 else option for option in options]
    return f"Which one? {', '.join(names)}."


def correct(text: str) -> tuple[str, list[list[str]]]:
    """Common mishearings that would not make sense to the robot, corrected."""
    fixes = []
    for pattern, meant in MISHEARD:
        def fix(found: re.Match, meant: str = meant) -> str:
            if found[0].lower() != meant.lower():
                fixes.append([found[0], meant])
            return meant
        text = re.sub(pattern, fix, text, flags=re.IGNORECASE)
    return text, fixes


def as_answer(text: str, options: list[str]) -> str | None:
    """The option that was meant, for a short answer such as "B" or "bin A, please"."""
    said = re.sub(r"[^\w\s]", " ", text.lower())
    said = " ".join(said.split())
    said = re.sub(r"^(?:(?:put|move)\s+(?:it|them|those)\s+)?(?:(?:in|into|to)\s+)?(?:the\s+)?"
                  r"(?:(?:bin|been|bean|ben|letter|capital)\s+)?", "", said)
    said = re.sub(r"\s+(?:please|bin)$", "", re.sub(r"\s+please$", "", said))
    if len(parts := set(re.split(r"\s+(?:bin|been)\s+", said))) == 1:  # "bin A, bin A"
        said = parts.pop()
    for option in options:
        if said and said in ANSWERS.get(option.lower(), (option.lower(),)):
            return option
    return None


def keep(folder: Path, sound: np.ndarray, heard: Heard, number: int) -> None:
    """Save a recording of a test sentence, by its number, and what was understood. Only for the
    voice test, which you turn on yourself."""
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{time.strftime('%Y-%m-%d_%H-%M-%S')}-{time.time_ns() // 1_000_000 % 1000:03d}"
    with wave.open(str(folder / f"{name}.wav"), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())
    (folder / f"{name}.json").write_text(json.dumps(
        {"number": number, "written": heard.written, "text": heard.text, "fixes": heard.fixes,
         "problem": heard.problem}, indent=1))


def recordings(folder: Path) -> dict[int, np.ndarray]:
    """The last recording of each test sentence, by its number."""
    found = {}
    for notes in sorted(folder.glob("*.json")):
        with wave.open(str(notes.with_suffix(".wav"))) as file:
            sound = np.frombuffer(file.readframes(file.getnframes()), "<i2")
        found[int(json.loads(notes.read_text())["number"])] = sound.astype(np.float32) / 32768
    return dict(sorted(found.items()))


def word_errors(said: str, written: str) -> int:
    """How many words are wrong, missing or too many."""
    a, b = (re.sub(r"[^\w\s]", " ", text.lower()).split() for text in (said, written))
    row = list(range(len(b) + 1))
    for i, word in enumerate(a, start=1):
        last, row[0] = row[0], i
        for j, other in enumerate(b, start=1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (word != other))
    return row[-1]


def main() -> None:
    try:
        from faster_whisper import download_model
    except ImportError:
        raise SystemExit("First run: pip install -r requirements-voice.txt") from None
    print(f"Getting the speech model {MODEL} (about 150 MB, once)")
    print(f"Ready: {download_model(MODEL)}")


if __name__ == "__main__":
    main()
