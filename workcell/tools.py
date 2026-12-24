"""The tools that planners act through, the job memory, and running a job (TASKS.md 2.3).

A planner reads an instruction, and acts only by calling the tools of a `Toolbox`. It never
sees true part positions, only what the tools return. There are two: offline_planner.py
follows fixed rules, and ai_planner.py uses an AI model.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from workcell.inspection import check_close_up
from workcell.layout import BINS
from workcell.log import EventLog
from workcell.operator import Operator
from workcell.skills import Robot, SkillResult

MAX_TRIES = 3  # picks of one part before giving up on it
MAX_ACTIONS = 200  # in one job; the longest one with 8 parts took 85
YES_FINISH = "Yes, finish for free"
ANSWER_WITHIN = 60.0  # simulated seconds to answer a question


def _tool(name: str, description: str, **properties: Any) -> dict:
    return {
        "name": name, "description": description, "strict": True,
        "input_schema": {"type": "object", "properties": properties,
                         "required": list(properties), "additionalProperties": False},
    }


_PART = {"type": "string", "description": "A part id from the latest look, such as p3."}

TOOLS = [
    _tool("look", "Find the parts on the table and the moving belt with the overhead camera. "
          "Returns each part's id, color, shape, position in meters, whether it is on the belt, "
          "and its speed. It cannot see damage, or parts already in bins. A part with refound "
          "was lost from view for a while, so check it for damage again if that matters."),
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

# Only offered when there is someone to answer.
ASK = _tool("ask", "Ask the operator one short question, and wait for the answer. Only once per "
            "instruction, and only if a wrong guess would matter: parts cannot come back out of "
            "a bin.", question={"type": "string", "description": "One short, plain question."},
            options={"type": "array", "items": {"type": "string"}, "description":
                     "Two to four short answers to choose from."})


# --- tools and job memory -------------------------------------------------------------


@dataclass
class JobPart:
    """What is known about one part, and what became of it."""

    id: str
    color: str
    shape: str
    status: str = "todo"  # todo, held, done, skipped, failed, lost or misplaced
    defect: str | None = None  # None until inspected, then "none" or the type
    bin: str | None = None
    tries: int = 0
    note: str = ""
    from_belt: bool = False  # it still counts as a belt part after it fell on the table
    turned: bool = False  # it was in the cup since it was inspected, so another side may be up

    def brief(self) -> dict:
        """This part's line in the job memory, for the planner."""
        known = {"id": self.id, "color": self.color, "shape": self.shape, "status": self.status,
                 "defect": self.defect or "not inspected"}
        return known | ({"bin": self.bin} if self.bin else {}) | (
            {"note": self.note} if self.note else {})


class Toolbox:
    """Runs tool calls on the robot, logs them, and remembers the state of the job."""

    def __init__(self, robot: Robot, log: EventLog | None = None,
                 operator: Operator | None = None):
        self.robot = robot
        self.operator = operator  # None if nobody is there to answer or to change the job
        self.actions, self.max_actions = 0, MAX_ACTIONS
        self._asked = False
        self._meant: dict[str, str] = {}  # the bin that each lost part was on its way to
        self._why = ""  # the reason for the tool that is running
        self.log = log or EventLog()
        self.parts: dict[str, JobPart] = {}
        self.seen: dict[str, dict] = {}  # the parts in the latest look
        self.summary: str | None = None
        self.refused = False

    @property
    def tools(self) -> list[dict]:
        """The tools that the planner is offered."""
        return [*TOOLS, ASK] if self.operator else TOOLS

    @property
    def changed(self) -> bool:
        """Whether the operator has given a new instruction that nobody has dealt with yet."""
        return self.operator is not None and self.operator.has_changed

    def new_question(self) -> None:
        """A new instruction may need a question of its own."""
        self._asked = False

    def start_over(self) -> None:
        """Think again about every part that was left where it is, for a new instruction."""
        self.new_question()
        for part in self.with_status("skipped"):
            part.status, part.note = "todo", ""

    def tally(self) -> dict:
        """How many parts ended up where, counted from the job memory: the numbers to report."""
        bins = Counter(p.bin for p in self.with_status("done", "misplaced"))
        rest = Counter(p.status for p in self.parts.values() if p.status != "done")
        return {"parts_seen": len(self.parts), "in_bins": dict(bins), **rest}

    @property
    def finished(self) -> bool:
        return self.summary is not None

    def with_status(self, *statuses: str) -> list[JobPart]:
        return [p for p in self.parts.values() if p.status in statuses]

    def job(self) -> list[dict]:
        """The job memory, for the planner."""
        return [p.brief() for p in self.parts.values()]

    def call(self, tool: str, arguments: dict | None = None, why: str | None = None) -> dict:
        """Run one tool. Never raises on a bad call: the result says what was wrong.

        `why` is the planner's reason, for the log.
        """
        arguments = arguments or {}
        started = self.robot.cell.time
        problem = _check_arguments(tool, arguments)
        if problem:
            result = {"ok": False, "error": "bad_call", "message": problem}
        else:
            if tool not in ("home", "report"):
                if self.actions >= self.max_actions:
                    raise OutOfActions
                self.actions += 1
            self.log.starting(tool, arguments)
            self._why = why or ""
            result = getattr(self, f"_{tool}")(**arguments)
        photo = self.robot.close_up if tool == "inspect" and result["ok"] else None
        self.log.add("tool", started, photo, tool=tool, args=arguments, result=result,
                     seconds=round(self.robot.cell.time - started, 2),
                     **({"why": why} if why else {}))
        return result

    def _look(self) -> dict:
        result = self._plain(self.robot.look())
        if result["ok"]:
            self.seen = {p["id"]: p for p in result["parts"]}
            for part_id, bin in result.get("fell_in", {}).items():
                fallen = self.parts.get(part_id)
                if fallen:
                    fallen.status = "done" if self._meant.get(part_id) == bin else "misplaced"
                    fallen.bin, fallen.note = bin, "fell in later"
            for part in result["parts"]:
                known = self.parts.setdefault(
                    part["id"], JobPart(
                        part["id"], part["color"], part["shape"], from_belt=part["on_belt"]))
                known.shape = part["shape"]  # a later look may see it better
                if part.get("refound"):  # it may be another part that looks the same
                    # The same part keeps its damage: it may have landed with that side down.
                    if not (part.get("same_part") and known.defect not in (None, "none")):
                        known.defect = JobPart.defect
                    if known.status == "skipped":
                        known.status, known.note = "todo", ""
                if known.status == "lost":
                    known.status, known.note = "todo", ""
            for part in self.with_status("todo"):
                if part.id not in self.seen:
                    part.status, part.note = "lost", "no longer in view"
        return result

    def _inspect(self, part_id: str) -> dict:
        result = self._plain(self.robot.inspect(part_id))
        if result["ok"] and part_id in self.parts:
            part = self.parts[part_id]
            if part.turned and not result["defect"] and part.defect not in (None, "none"):
                result["known_damage"] = part.defect
                result["message"] = "this side is fine, but the part was found damaged before"
            else:
                part.defect = result["type"] if result["defect"] else "none"
            part.turned = False
        return result

    def _pick(self, part_id: str) -> dict:
        result = self._plain(self.robot.pick_part(part_id))
        part = self.parts.get(part_id)
        if part is None:
            return result
        if result["ok"]:
            part.status, part.note, part.turned = "held", "", True
        elif self.robot.cell.attached and result["error"] != "already_holding":
            part.status, part.note, part.turned = "held", result["error"], True
        elif result["error"] not in ("already_holding", "too_late", "other_shape"):
            part.tries += 1
            part.note = result["error"]
            if part.tries >= MAX_TRIES or result["error"] in ("unreachable", "unsafe"):
                part.status = "failed"
        return result

    def _place(self, bin: str) -> dict:
        result = self._plain(self.robot.place(bin))
        for part in self.with_status("held"):
            self._meant[part.id] = bin
            if result["ok"]:
                part.status, part.bin = "done", bin
            elif result["error"] == "wrong_bin":
                part.status, part.bin = "misplaced", result["fell_into"]
                part.note = f"slipped on the way to {bin}"
            elif not self.robot.cell.attached:  # if it is seen again, it is still to do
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
        if self.operator is None:
            self.robot.wait(seconds)
            return {"ok": True}
        until = self.robot.cell.time + seconds
        while (left := until - self.robot.cell.time) > 1e-6 and not self.changed:
            self.robot.wait(min(0.2, left))
        return {"ok": True}

    def _ask(self, question: str, options: list[str]) -> dict:
        if self.operator is None or self._asked:
            return {"ok": False, "error": "no_more_questions", "message": "choose the most "
                    "reasonable reading, and state it in the report"}
        self._asked = True
        self.operator.ask(question, options, self._why)
        until = self.robot.cell.time + ANSWER_WITHIN
        try:
            while self.robot.cell.time < until and not self.changed:
                answer = self.operator.take_answer()
                if answer is not None:
                    return {"ok": True, "answer": answer}
                self.robot.wait(0.1)
        finally:
            self.operator.close_question()
        return {"ok": False, "error": "no_answer", "message": "choose the most reasonable "
                "reading, and state it in the report"}

    def put_back(self, why: str) -> bool:
        """Put the held part down on the table. Not a tool: the planner never decides this."""
        started = self.robot.cell.time
        self.log.starting("put_back", {})
        result = self._plain(self.robot.put_back())
        for part in self.with_status("held"):
            if result["ok"]:
                part.status = "todo"
            elif not self.robot.cell.attached:
                part.status, part.note = "lost", result["error"]
        self.log.add("tool", started, tool="put_back", args={}, result=result, why=why,
                     seconds=round(self.robot.cell.time - started, 2))
        return result["ok"]

    def what_is_left(self) -> str:
        """Where the job stands, in short sentences."""
        said = [f"{count} in {'reject' if name == 'reject' else 'bin ' + name}"
                for name, count in sorted(self.tally()["in_bins"].items())]
        text = f"Done: {', '.join(said)}." if said else "No part is in a bin yet."
        for word, status in (("Still to do", "todo"), ("Still in the cup", "held"),
                             ("Lost from view", "lost"), ("Failed", "failed"),
                             ("Fell into the wrong bin", "misplaced")):
            parts = [f"{p.color} {p.shape}" for p in self.with_status(status)]
            if parts:
                text += f" {word}: {', '.join(parts)}."
        return text

    def _home(self) -> dict:
        return self._plain(self.robot.home())

    def _report(self, summary: str, refused: bool) -> dict:
        self.summary, self.refused = summary, refused
        return {"ok": True}

    @staticmethod
    def _plain(result: SkillResult) -> dict:
        return {"ok": result.ok, **({} if result.ok else {"error": result.error}),
                **result.details}


KINDS: dict[str, tuple[type, ...]] = {
    "string": (str,), "number": (int, float), "boolean": (bool,), "array": (list,)}


def _check_arguments(tool: str, arguments: dict[str, Any]) -> str | None:
    schema = next((t["input_schema"] for t in [*TOOLS, ASK] if t["name"] == tool), None)
    if schema is None:
        return f"there is no tool called {tool}"
    if set(arguments) != set(schema["properties"]):
        return f"{tool} needs exactly these arguments: {list(schema['properties'])}"
    properties: dict[str, dict[str, Any]] = schema["properties"]
    for name, value in arguments.items():
        rule = properties[name]
        kinds = KINDS[rule["type"]]
        if not isinstance(value, kinds) or (rule["type"] == "number" and isinstance(value, bool)):
            return f"{name} must be a {rule['type']}"
        if isinstance(value, list) and not (2 <= len(value) <= 4 and all(
                isinstance(item, str) for item in value)):
            return f"{name} must be two to four short texts"
        if "enum" in rule and value not in rule["enum"]:
            return f"{name} must be one of {rule['enum']}"
        if name == "seconds" and not 0 <= float(arguments[name]) <= 20:
            return "seconds must be from 0 to 20"
    return None


@dataclass
class JobResult:
    """How a whole job went."""

    ok: bool  # the planner finished the job itself, and nothing failed
    summary: str
    refused: bool = False
    parts: list[dict] = field(default_factory=list)
    steps: int = 0
    seconds: float = 0.0  # simulated
    thinking_seconds: float = 0.0
    tokens: dict = field(default_factory=dict)
    tally: dict = field(default_factory=dict)  # see Toolbox.tally


class OutOfActions(Exception):
    """The job used up all its actions. Ends the job, whatever the planner wants."""


class Backup(Protocol):
    """A planner that can take over a job from another one."""

    name: str

    def can_finish(self, instructions: list[str]) -> bool: ...

    def finish(self, instructions: list[str], toolbox: Toolbox, since: float) -> str | None:
        """Go on with a job that began at time `since`. Returns what `Planner.run` returns."""


class Planner(Protocol):
    """What a planner must offer."""

    name: str

    def run(self, instruction: str, toolbox: Toolbox) -> str | None:
        """Carry out the instruction. Returns what stopped it, or None if nothing did."""


def _within_limit(toolbox: Toolbox, work: Callable[[], str | None]) -> str | None:
    try:
        return work()
    except OutOfActions:
        return f"the job used all of its {toolbox.max_actions} actions"


def _hand_over(backup: Backup, instruction: str, toolbox: Toolbox, problem: str,
               started: float) -> str | None:
    """Offer to finish a job without the AI. Returns what is still wrong, if anything."""
    instructions = [instruction, *(e["instruction"] for e in toolbox.log.events
                                   if e["kind"] == "change" and e["ok"])]
    if toolbox.operator is None:
        return problem
    if not backup.can_finish(instructions):
        return f"{problem}. The free planner does not understand this instruction"
    toolbox.new_question()
    offer = f"{problem[0].upper()}{problem[1:]}. Should the free planner finish the job?"
    reply = toolbox.call("ask", {"question": offer, "options": [YES_FINISH, "No, stop here"]},
                         "It follows fixed rules and uses the simple damage check. "
                         "It costs nothing.")
    if reply.get("answer") != YES_FINISH:
        return problem
    toolbox.robot.inspector = check_close_up  # the AI's would fail too
    toolbox.log.add("planner", toolbox.robot.cell.time, planner=backup.name, why=problem)
    toolbox.start_over()
    problem_now = _within_limit(toolbox, lambda: backup.finish(instructions, toolbox, started))
    if problem_now and toolbox.robot.cell.attached:
        toolbox.put_back(f"The job stopped early: {problem_now}. The part waits on the table.")
    toolbox.robot.home()
    return problem_now


def run_job(
    planner: Planner, instruction: str, robot: Robot, log: EventLog | None = None,
    operator: Operator | None = None, backup: Backup | None = None,
) -> JobResult:
    """Carry out an instruction with a planner, from start to report.

    If the planner has to stop early, such as an AI that cannot be reached, the robot puts down
    what it holds and folds back. With a `backup`, it then offers the operator to go on with that.
    """
    toolbox = Toolbox(robot, log, operator)
    started = robot.cell.time
    toolbox.log.add("instruction", started, instruction=instruction, planner=planner.name,
                    seed=getattr(robot.cell, "seed", None))
    problem = _within_limit(toolbox, lambda: planner.run(instruction, toolbox))
    if problem and robot.cell.attached:
        toolbox.put_back(f"The job stopped early: {problem}. The part waits on the table.")
    if not toolbox.refused:
        robot.home()
    if (problem and backup and not robot.cell.attached
            and toolbox.actions < toolbox.max_actions):
        problem = _hand_over(backup, instruction, toolbox, problem, started)
    result = JobResult(
        ok=problem is None and not toolbox.with_status("failed", "held", "misplaced"),
        summary=toolbox.summary or f"Stopped early: {problem}. {toolbox.what_is_left()}",
        refused=toolbox.refused, parts=toolbox.job(),
        steps=sum(e["kind"] == "tool" for e in toolbox.log.events),
        seconds=round(robot.cell.time - started, 1),
        thinking_seconds=round(getattr(planner, "thinking_seconds", 0.0), 1),
        tokens=dict(getattr(planner, "tokens", {})), tally=toolbox.tally(),
    )
    toolbox.log.add("end", robot.cell.time, ok=result.ok, summary=result.summary,
                    problem=problem, tokens=result.tokens, tally=result.tally)
    return result
