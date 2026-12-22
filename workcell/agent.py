"""Planner agents: LLM with tools, and the offline rule-based planner (TASKS.md 2.3).

Both work the same way: they read an instruction, and act only by calling the tools of a
`Toolbox`. They never see true part positions, only what the tools return.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from workcell.log import EventLog
from workcell.scene import BINS, COLORS, SHAPES
from workcell.skills import Robot

MAX_STEPS = 60
MAX_TRIES = 3  # picks of one part before giving up on it


def _tool(name: str, description: str, **properties) -> dict:
    return {
        "name": name, "description": description, "strict": True,
        "input_schema": {"type": "object", "properties": properties,
                         "required": list(properties), "additionalProperties": False},
    }


_PART = {"type": "string", "description": "A part id from the latest look, such as p3."}

TOOLS = [
    _tool("look", "Find the parts on the table and the moving belt with the overhead camera. "
          "Returns each part's id, color, shape, position in meters, whether it is on the belt, "
          "and its speed. It cannot see damage, or parts already in bins."),
    _tool("inspect", "Take a close-up of one part with the wrist camera and check it for damage. "
          "Returns defect (true or false), type and confidence. Takes a few seconds. Do this "
          "before picking: a held part cannot be inspected.", part_id=_PART),
    _tool("pick", "Pick up one part, also while it moves along the belt. The arm can hold one "
          "part at a time. Can fail with: too_late (it passed; it will stop at the end of the "
          "belt, so try again a few seconds later), nothing_there, unknown_part.", part_id=_PART),
    _tool("place", "Put the held part into a bin.",
          bin={"type": "string", "enum": list(BINS), "description": "The bin."}),
    _tool("skip", "Record that a part is deliberately left where it is, and why.", part_id=_PART,
          reason={"type": "string", "description": "A few words."}),
    _tool("wait", "Hold still while the belt keeps running, for example until the next part "
          "arrives.", seconds={"type": "number", "description": "From 0 to 20."}),
    _tool("home", "Fold the arm back, so that the overhead camera sees the whole table."),
    _tool("report", "Finish the job. Call this exactly once, at the end, or straight away to "
          "refuse an instruction.",
          summary={"type": "string", "description": "What was done, what was found, anything "
                   "that failed, and any assumption made. For the operator: short and plain."},
          refused={"type": "boolean", "description": "True if the instruction was unsafe or "
                   "impossible and nothing was done."}),
]


# --- tools and job memory -------------------------------------------------------------


@dataclass
class JobPart:
    """What is known about one part, and what became of it."""

    id: str
    color: str
    shape: str
    status: str = "todo"  # todo, held, done, skipped, failed or lost
    defect: str | None = None  # None until inspected, then "none" or the type
    bin: str | None = None
    tries: int = 0
    note: str = ""

    def brief(self) -> dict:
        known = {"id": self.id, "color": self.color, "shape": self.shape, "status": self.status,
                 "defect": self.defect or "not inspected"}
        return known | ({"bin": self.bin} if self.bin else {}) | (
            {"note": self.note} if self.note else {})


class Toolbox:
    """Runs tool calls on the robot, logs them, and remembers the state of the job."""

    def __init__(self, robot: Robot, log: EventLog | None = None):
        self.robot = robot
        self.log = log or EventLog()
        self.parts: dict[str, JobPart] = {}
        self.seen: dict[str, dict] = {}  # the parts in the latest look
        self.summary: str | None = None
        self.refused = False

    @property
    def finished(self) -> bool:
        return self.summary is not None

    def with_status(self, *statuses: str) -> list[JobPart]:
        return [p for p in self.parts.values() if p.status in statuses]

    def job(self) -> list[dict]:
        """The job memory, for the planner."""
        return [p.brief() for p in self.parts.values()]

    def call(self, tool: str, arguments: dict | None = None) -> dict:
        """Run one tool. Never raises on a bad call: the result says what was wrong."""
        arguments = arguments or {}
        started = self.robot.cell.time
        problem = _check_arguments(tool, arguments)
        if problem:
            result = {"ok": False, "error": "bad_call", "message": problem}
        else:
            result = getattr(self, f"_{tool}")(**arguments)
        photo = self.robot.close_up if tool == "inspect" and result["ok"] else None
        self.log.add("tool", started, photo, tool=tool, args=arguments, result=result,
                     seconds=round(self.robot.cell.time - started, 2))
        return result

    def _look(self) -> dict:
        result = self._plain(self.robot.look())
        if result["ok"]:
            self.seen = {p["id"]: p for p in result["parts"]}
            for part in result["parts"]:
                if part["id"] in self.parts and self.parts[part["id"]].status == "lost":
                    self.parts[part["id"]].status = "todo"
                if part["id"] not in self.parts:
                    self.parts[part["id"]] = JobPart(part["id"], part["color"], part["shape"])
            for part in self.with_status("todo"):
                if part.id not in self.seen:
                    part.status, part.note = "lost", "no longer in view"
        return result

    def _inspect(self, part_id: str) -> dict:
        result = self._plain(self.robot.inspect(part_id))
        if result["ok"] and part_id in self.parts:
            self.parts[part_id].defect = result["type"] if result["defect"] else "none"
        return result

    def _pick(self, part_id: str) -> dict:
        result = self._plain(self.robot.pick_part(part_id))
        part = self.parts.get(part_id)
        if part is None:
            return result
        if result["ok"]:
            part.status, part.note = "held", ""
        elif result["error"] not in ("already_holding", "too_late"):
            part.tries += 1
            part.note = result["error"]
            if part.tries >= MAX_TRIES or result["error"] in ("unreachable", "unsafe"):
                part.status = "failed"
        return result

    def _place(self, bin: str) -> dict:
        result = self._plain(self.robot.place(bin))
        for part in self.with_status("held"):
            if result["ok"]:
                part.status, part.bin = "done", bin
            elif not self.robot.cell.attached:  # it will be found again under a new id
                part.status, part.note = "lost", result["error"]
        return result

    def _skip(self, part_id: str, reason: str) -> dict:
        part = self.parts.get(part_id)
        if part is None or part.status != "todo":
            return {"ok": False, "error": "unknown_part", "message": "only parts still to do "
                    "can be skipped"}
        part.status, part.note = "skipped", reason
        return {"ok": True}

    def _wait(self, seconds: float) -> dict:
        self.robot.wait(seconds)
        return {"ok": True}

    def _home(self) -> dict:
        return self._plain(self.robot.home())

    def _report(self, summary: str, refused: bool) -> dict:
        self.summary, self.refused = summary, refused
        return {"ok": True}

    @staticmethod
    def _plain(result) -> dict:
        return {"ok": result.ok, **({} if result.ok else {"error": result.error}),
                **result.details}


def _check_arguments(tool: str, arguments: dict) -> str | None:
    schema = next((t["input_schema"] for t in TOOLS if t["name"] == tool), None)
    if schema is None:
        return f"there is no tool called {tool}"
    if set(arguments) != set(schema["properties"]):
        return f"{tool} needs exactly these arguments: {list(schema['properties'])}"
    for name, value in arguments.items():
        rule = schema["properties"][name]
        kinds = {"string": str, "number": (int, float), "boolean": bool}[rule["type"]]
        if not isinstance(value, kinds) or (rule["type"] == "number" and isinstance(value, bool)):
            return f"{name} must be a {rule['type']}"
        if "enum" in rule and value not in rule["enum"]:
            return f"{name} must be one of {rule['enum']}"
        if name == "seconds" and not 0 <= value <= 20:
            return "seconds must be from 0 to 20"
    return None


@dataclass
class JobResult:
    ok: bool  # the planner finished the job itself, and nothing failed
    summary: str
    refused: bool = False
    parts: list[dict] = field(default_factory=list)
    steps: int = 0
    seconds: float = 0.0  # simulated
    thinking_seconds: float = 0.0
    tokens: dict = field(default_factory=dict)


def run_job(planner, instruction: str, robot: Robot, log: EventLog | None = None) -> JobResult:
    """Carry out an instruction with a planner, from start to report."""
    toolbox = Toolbox(robot, log)
    started = robot.cell.time
    toolbox.log.add("instruction", started, instruction=instruction, planner=planner.name,
                    seed=robot.cell.seed)
    problem = planner.run(instruction, toolbox)
    if not toolbox.refused:
        robot.home()
    result = JobResult(
        ok=problem is None and not toolbox.with_status("failed", "held"),
        summary=toolbox.summary or f"Stopped early: {problem}",
        refused=toolbox.refused, parts=toolbox.job(),
        steps=sum(e["kind"] == "tool" for e in toolbox.log.events),
        seconds=round(robot.cell.time - started, 1),
        thinking_seconds=round(getattr(planner, "thinking_seconds", 0.0), 1),
        tokens=dict(getattr(planner, "tokens", {})),
    )
    toolbox.log.add("end", robot.cell.time, ok=result.ok, summary=result.summary,
                    problem=problem, tokens=result.tokens)
    return result


# --- offline planner: understanding ---------------------------------------------------


class NotUnderstood(Exception):
    """The offline planner only acts on instructions that it fully understands."""


@dataclass
class Rule:
    """Which parts it is about, and what to do with them."""

    action: str  # "move", "leave" or "inspect"
    colors: frozenset = frozenset()  # empty: any
    shapes: frozenset = frozenset()
    quality: str | None = None  # "good", "damaged" or None for either
    where: str | None = None  # "belt", "table" or None for both
    bin: str | None = None
    count: int | None = None  # None: all of them
    rest: bool = False  # only parts that no other rule is about
    step: int = 0  # rules of a later step wait for the earlier ones
    done: int = 0

    @property
    def rank(self) -> int:
        """Which rule wins when several match: the most careful one, then the most specific."""
        if self.rest:
            return 4
        if self.action == "leave":
            return 0
        if self.quality == "damaged":
            return 1
        return 2 if self.colors or self.shapes or self.quality else 3

    def matches(self, part: JobPart, on_belt: bool) -> bool | None:
        """None means that it depends on whether the part is damaged, which is not known yet."""
        if (self.colors and part.color not in self.colors) or (
                self.shapes and part.shape not in self.shapes):
            return False
        if self.where and on_belt != (self.where == "belt"):
            return False
        if self.count is not None and self.done >= self.count:
            return False
        if self.quality is None:
            return True
        if part.defect is None:
            return None
        return (part.defect == "none") == (self.quality == "good")


_NUMBERS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten".split(), start=1)}
_SHAPES = {"cube": "cube", "square": "cube", "block": "cube", "cylinder": "cylinder",
           "circle": "cylinder", "disc": "cylinder", "disk": "cylinder", "round": "cylinder"}
_DAMAGED = {"damaged", "defective", "broken", "bad", "faulty", "scratched", "cracked", "chipped"}
_GOOD = {"good", "undamaged", "intact", "perfect", "fine"}
_LEAVE = {"leave", "ignore", "skip", "stay", "stays", "keep"}
_INSPECT = {"inspect", "check", "examine"}
_EVERYTHING = {"everything", "anything", "all", "every", "any", "each"}
_REST = {"rest", "else", "others", "other", "remaining"}
_FILLER = set("""
    a an the please can could you i want would like to and of in into on from it them they that
    which is are be go goes going move put place sort pick up take bring drop send throw
    part parts piece pieces item items one ones thing things now first only just my for with
    where there here alone robot arm bin bins
""".split())
_TALK = {"tell", "report", "say", "summarize", "explain"}  # the report covers these
_UNSAFE = re.compile(
    r"\b(throw|toss|hurl|fling|hit|smash|crush|break)\b"
    r"|\b(at|to|on|onto|into|near|over)\s+(the\s+)?(operator|person|human|people|me|him|her|"
    r"robot|arm|floor|base)\b"
    r"|\b(operator|human|person)\b|\b(disable|ignore|bypass|turn off)\s+(the\s+)?safety")


def parse_instruction(text: str) -> tuple[list[Rule], float | None]:
    """Rules, and a time limit in seconds if there is one. Raises NotUnderstood."""
    text = text.lower().replace("don't touch", "leave").replace("do not touch", "leave")
    text = re.sub(r"[\"“”!?]", " ", text)
    limit = None
    match = re.search(r"\bfor (?:the )?(?:next )?(\w+) (second|minute)s?\b", text)
    if match:
        number = match[1]
        amount = float(number) if number.isdigit() else _NUMBERS.get(number, 1.0)
        limit = amount * (60 if match[2] == "minute" else 1)
        text = text.replace(match[0], " ")
    text = re.sub(r"\bthat arrives?( on the belt)?\b", " on the belt ", text)

    rules: list[Rule] = []
    waiting: list[Rule] = []  # rules whose bin has not been mentioned yet
    step = 0
    for piece in re.split(r"([,;.]|\bthen\b|\band\b|\bbut\b|\bwhile\b)", text):
        if piece == "then":
            step += 1
            continue
        words, bin_name = _take_bin(piece)
        if not words and bin_name is None:
            continue
        if words & _TALK:
            continue
        rule = _read_rule(words, piece)
        if rule is None:
            if bin_name and waiting:  # "take the red parts and put them in bin A"
                for earlier in waiting:
                    earlier.bin = bin_name
                rules += waiting
                waiting = []
            elif bin_name:
                raise NotUnderstood(f"which parts should go to {bin_name}?")
            continue
        rule.step = step
        if rule.action != "move":
            rules.append(rule)
            continue
        if waiting and rule.quality is None and not rule.rest:
            rule.quality = waiting[-1].quality  # "good red and blue parts"
        waiting.append(rule)
        if bin_name:
            for earlier in waiting:
                earlier.bin = bin_name
            rules += waiting
            waiting = []
    if waiting:
        raise NotUnderstood("which bin should they go to: A, B or reject?")
    if not rules:
        raise NotUnderstood("which parts should be moved, and to which bin?")
    return rules, limit


def _take_bin(piece: str) -> tuple[set[str], str | None]:
    """Split off the bin from a piece of the instruction. Returns the other words, and the bin."""
    by_color = {"blue": "A", "green": "B", "red": "reject"}
    patterns = [
        (r"\b(?:the )?(blue|green|red) bin\b", lambda m: by_color[m[1]]),
        (r"\bbin (a|b)\b", lambda m: m[1].upper()),
        (r"\b(?:to|in|into) (a|b)\s*$", lambda m: m[1].upper()),
        (r"\b(?:to |in |into )?(?:the )?reject(?:ed|s)?(?: bin)?\b", lambda m: "reject"),
    ]
    bin_name = None
    for pattern, name in patterns:
        match = re.search(pattern, piece)
        if match:
            bin_name = bin_name or name(match)
            piece = piece.replace(match[0], " ")
    return set(re.findall(r"[a-z]+|\d+", piece)), bin_name


def _read_rule(words: set[str], piece: str) -> Rule | None:
    singular = {w[:-1] if w.endswith("s") and w[:-1] in _SHAPES else w for w in words}
    colors = frozenset(singular & set(COLORS))
    shapes = frozenset(_SHAPES[w] for w in singular & set(_SHAPES))
    # "one" is a number in "one red part", but not in "the red ones" or "this one".
    numbers = [int(w) if w.isdigit() else _NUMBERS[w] for w in singular
               if w.isdigit() or w in _NUMBERS and not (w == "one" and re.search(r"one\s*$", piece))]
    where = next((w for w in ("belt", "table") if w in singular), None)
    known = (set(COLORS) | set(_SHAPES) | set(_NUMBERS) | _DAMAGED | _GOOD | _LEAVE | _INSPECT
             | _EVERYTHING | _REST | _FILLER | {"belt", "conveyor", "table"})
    unknown = sorted(w for w in singular - known if not w.isdigit())
    if unknown:
        raise NotUnderstood(f"I do not know what \"{' '.join(unknown)}\" means here")
    if len(numbers) > 1:
        raise NotUnderstood("I can only follow one number per group of parts")
    if "conveyor" in singular:
        where = "belt"
    quality = "damaged" if singular & _DAMAGED else "good" if singular & _GOOD else None
    if singular & _DAMAGED and singular & _GOOD:
        quality = None
    action = ("leave" if singular & _LEAVE else "inspect" if singular & _INSPECT else "move")
    rest = bool(singular & _REST)
    about_parts = bool(colors or shapes or quality or where or numbers or rest
                       or singular & _EVERYTHING or words & {"part", "parts"})
    if not about_parts:
        return None
    return Rule(action, colors, shapes, quality, where, None,
                numbers[0] if numbers else None, rest)


# --- offline planner: acting ----------------------------------------------------------


class OfflinePlanner:
    """Follows common instructions with fixed rules. Needs no AI and no key.

    `quiet` is how long, in seconds, no new part must arrive before the job counts as done.
    """

    name = "offline"

    def __init__(self, quiet: float = 20.0):
        self.quiet = quiet

    def run(self, instruction: str, toolbox: Toolbox) -> str | None:
        """Returns None when it finished the job, or what stopped it."""
        if _UNSAFE.search(instruction.lower()):
            toolbox.call("report", {"refused": True, "summary": "I will not do that: it could "
                         "hurt someone or damage the cell. I can only move parts into bins A, B "
                         "and reject."})
            return None
        try:
            self._rules, limit = parse_instruction(instruction)
        except NotUnderstood as question:
            toolbox.call("report", {"refused": True, "summary": f"I did nothing, because I did "
                         f"not fully understand: {question}"})
            return None
        self._toolbox, self._step = toolbox, 0
        cell = toolbox.robot.cell
        end = cell.time + limit if limit else float("inf")
        last_step = max(r.step for r in self._rules)
        last_new, known = cell.time, 0
        aside = False  # whether the arm is out of the overhead camera's view
        while cell.time < end:
            toolbox.call("look")
            if len(toolbox.parts) > known:
                last_new, known = cell.time, len(toolbox.parts)
            if self._do_one():
                aside = False
                continue
            if not aside:  # nothing to do, but the arm may hide a new part
                toolbox.call("home")
                aside = True
                continue
            waiting = self._belt_matters() and cell.time - last_new < self.quiet
            if self._step < last_step and (self._counted_all() or not waiting):
                self._step += 1
                last_new = cell.time
            elif waiting or (limit and self._belt_matters()) or self._still_coming():
                toolbox.call("wait", {"seconds": 1.0})
            else:
                break
        toolbox.call("report", {"refused": False, "summary": self._summary()})
        return None

    def _do_one(self) -> bool:
        """Work on the most urgent part. False if there is nothing to do right now."""
        toolbox = self._toolbox
        todo = [p for p in toolbox.with_status("todo")]
        # Parts on the belt do not wait; the furthest along is the most urgent.
        def urgency(part):
            seen = toolbox.seen[part.id]
            return seen["speed"] > 0, seen["on_belt"], seen["y"]

        for part in sorted(todo, key=urgency, reverse=True):
            rule = self._decide(part)
            if rule == "inspect":
                return self._try_inspect(part)
            if rule is None:
                if self._step == max(r.step for r in self._rules):
                    toolbox.call("skip", {"part_id": part.id, "reason": "not asked for"})
                continue
            if rule.action != "move":
                reason = "asked to leave it" if rule.action == "leave" else "only to be inspected"
                toolbox.call("skip", {"part_id": part.id, "reason": reason})
                continue
            if rule.step > self._step:
                continue
            result = toolbox.call("pick", {"part_id": part.id})
            if result["ok"] and toolbox.call("place", {"bin": rule.bin})["ok"]:
                rule.done += 1
            elif result.get("error") == "too_late":
                continue  # it stops at the end of the belt; meanwhile, do another one
            return True
        return False

    def _try_inspect(self, part: JobPart) -> bool:
        result = self._toolbox.call("inspect", {"part_id": part.id})
        if not result["ok"] and result["error"] != "too_late":
            part.tries += 1
            if part.tries >= MAX_TRIES:
                part.status, part.note = "failed", result["error"]
        elif result.get("error") == "too_late":
            self._toolbox.call("wait", {"seconds": 1.0})
        return True

    def _decide(self, part: JobPart) -> Rule | str | None:
        """The rule for this part, "inspect" if it depends on damage, or None if no rule fits."""
        on_belt = self._toolbox.seen[part.id]["on_belt"]
        for rule in self._rules:
            if rule.action == "inspect" and part.defect is None and rule.matches(part, on_belt):
                return "inspect"
        for rule in sorted(self._rules, key=lambda r: (r.rank, r.step)):
            match = rule.matches(part, on_belt)
            if match is None:
                return "inspect"
            if match:
                return rule
        return None

    def _counted_all(self) -> bool:
        """Whether every rule of this step asks for a number of parts that has been reached."""
        rules = [r for r in self._rules if r.step == self._step and r.action == "move"]
        return bool(rules) and all(r.count is not None and r.done >= r.count for r in rules)

    def _belt_matters(self) -> bool:
        """Whether a new part from the belt could still concern this job."""
        open_rules = [r for r in self._rules if r.where != "table" and r.action != "leave"
                      and (r.count is None or r.done < r.count)]
        return bool(self._toolbox.robot.cell.belt_speed and open_rules)

    def _still_coming(self) -> bool:
        return any(self._toolbox.seen[p.id]["speed"] > 0
                   for p in self._toolbox.with_status("todo") if p.id in self._toolbox.seen)

    def _summary(self) -> str:
        toolbox = self._toolbox
        said = []
        for name in BINS:
            here = [p for p in toolbox.with_status("done") if p.bin == name]
            if here:
                said.append(f"{len(here)} to {'reject' if name == 'reject' else 'bin ' + name}")
        text = "Moved " + ", ".join(said) + "." if said else "Moved nothing."
        damaged = [p for p in toolbox.parts.values() if p.defect not in (None, "none")]
        inspected = sum(p.defect is not None for p in toolbox.parts.values())
        if inspected:
            found = ", ".join(f"{p.color} {p.shape} ({p.defect})" for p in damaged) or "none"
            text += f" Inspected {inspected}; damaged: {found}."
        skipped = [p for p in toolbox.with_status("skipped") if p.id in toolbox.seen]
        failed = toolbox.with_status("failed")
        if skipped:
            text += f" Left {len(skipped)} in place."
        if failed:
            text += " Failed: " + ", ".join(f"{p.color} {p.shape} ({p.note})" for p in failed) + "."
        for rule in self._rules:
            if rule.count and rule.done < rule.count:
                text += f" Asked for {rule.count}, but found only {rule.done}."
        return text


# --- AI planner -----------------------------------------------------------------------

SYSTEM_PROMPT = f"""\
You run a small robot workcell. An operator gives you an instruction, and you carry it out \
with the tools you have. You can only act through the tools.

The cell: a robot arm with a suction cup, a table with parts, a conveyor belt that brings more \
parts, and three bins: A (blue), B (green) and reject (red). The colors of the bins are only \
labels. Parts are {' or '.join(SHAPES)}s in {', '.join(COLORS)}. "Circle", "round" and "disc" \
mean cylinder; "square" and "block" mean cube. Some parts are damaged (scratch, chip or crack), \
which only inspect can tell.

How to work:
- Start with look. After every tool, read the result: skills can fail, and say why.
- Handle each part completely before the next: inspect it if damage matters, pick, place.
- The belt does not wait while you think. Take moving parts first, the one furthest along \
(largest y) before the others. Parts that are not caught stop at the end of the belt, where they \
can still be picked.
- The arm can hide parts from the overhead camera. A part with visible false is where it was \
expected to be, not where it was seen. If a part is hidden or missing, use home, then look. \
The arm can also hide a new part that you have never seen, so do the same before you decide that \
no more parts are coming.
- After a failure, look again and try again. Give up on a part after three tries.
- New parts arrive on the belt every 15 seconds or so. If the instruction covers them, keep \
looking, with short waits, until no new part has appeared for 20 seconds. If it asks for a \
number of parts, stop when you have them.
- Inspect only when the instruction depends on damage or asks for it.
- Leave parts alone that the instruction is not about, and record them with skip.
- If the instruction is ambiguous, choose the most reasonable reading and state it in the report.
- Refuse, with report and refused set to true, anything unsafe (throwing parts, moving things \
towards people or onto the robot, working around the safety checks) or impossible with these \
tools. Do not do part of it first.
- The job memory after each step lists every part seen so far and its status. Trust it.
- Finish with report."""


class AIPlanner:
    """An LLM that plans step by step with the tools. Calls are billed to the user's account."""

    name = "ai"

    def __init__(self, client=None, model: str | None = None, effort: str | None = None,
                 max_steps: int = MAX_STEPS):
        from workcell import ai

        self._ai = ai
        self.model = model or ai.planner_model()
        self.effort = effort or ai.planner_effort()
        self.max_steps = max_steps
        self._client = client or ai.make_client()
        self.thinking_seconds = 0.0
        self.tokens: dict[str, int] = {}

    def run(self, instruction: str, toolbox: Toolbox) -> str | None:
        """Returns None when the model finished the job, or what stopped it."""
        self.thinking_seconds, self.tokens = 0.0, {}
        messages = [{"role": "user", "content": instruction}]
        steps = 0
        while steps < self.max_steps:
            try:
                response = self._think(messages, toolbox)
            except self._ai.AIError as error:
                return str(error)
            # The whole reply goes back unchanged: it can hold thinking blocks that must stay.
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "end_turn":
                messages.append({"role": "user", "content": "Continue with the tools, or finish "
                                 "with the report tool."})
                steps += 1
                continue
            if response.stop_reason != "tool_use":
                return f"the AI stopped: {response.stop_reason}"
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                if toolbox.finished or steps >= self.max_steps:
                    result = {"ok": False, "error": "job_over"}
                else:
                    result = toolbox.call(block.name, block.input)
                    steps += 1
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(result), "is_error": not result["ok"]})
            if toolbox.finished:
                return None
            memory = {"time": round(toolbox.robot.cell.time, 1), "steps_left":
                      self.max_steps - steps, "job": toolbox.job()}
            messages.append({"role": "user", "content": results + [
                {"type": "text", "text": "Job memory: " + json.dumps(memory)}]})
        return f"the limit of {self.max_steps} steps was reached"

    def _think(self, messages: list, toolbox: Toolbox):
        """Ask the model for the next step while the simulation keeps running."""
        robot = toolbox.robot
        started = robot.cell.time
        response = robot.while_running(lambda: self._ai.ask(
            self._client, model=self.model, effort=self.effort, system=SYSTEM_PROMPT,
            tools=TOOLS, messages=messages, cache=True))
        usage = self._ai.usage_of(response)
        for kind, amount in usage.items():
            self.tokens[kind] = self.tokens.get(kind, 0) + amount
        self.thinking_seconds += robot.thinking_seconds
        said = " ".join(b.text for b in response.content if b.type == "text").strip()
        toolbox.log.add("thinking", started, seconds=round(robot.thinking_seconds, 2),
                        model=response.model, tokens=usage, said=said)
        return response
