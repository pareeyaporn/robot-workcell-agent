"""The offline planner: follows common instructions with fixed rules, no AI (TASKS.md 2.3)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from workcell.layout import BINS, COLORS
from workcell.tools import MAX_TRIES, JobPart, Toolbox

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
    this_one = re.search(r"one\s*$", piece)
    numbers = [int(w) if w.isdigit() else _NUMBERS[w] for w in singular
               if w.isdigit() or w in _NUMBERS and not (w == "one" and this_one)]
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


# --- offline planner: explaining ------------------------------------------------------


class Refused(Exception):
    """Why an instruction will not be carried out, for the operator."""


def _read(instruction: str) -> tuple[list[Rule], float | None]:
    if _UNSAFE.search(instruction.lower()):
        raise Refused("I will not do that: it could hurt someone or damage the cell. I can only "
                      "move parts into bins A, B and reject.")
    try:
        return parse_instruction(instruction)
    except NotUnderstood as question:
        raise Refused("I did nothing, because I did not fully understand: "
                      f"{question}") from question


def explain_plan(instruction: str) -> list[str]:
    """What the offline planner would do, in short sentences. Raises Refused."""
    rules, limit = _read(instruction)
    steps = ["Look over the cell"]
    if any(rule.quality for rule in rules):
        steps.append("Check parts for damage before moving them")
    for number in sorted({rule.step for rule in rules}):
        now = sorted((r for r in rules if r.step == number), key=lambda r: r.rank)
        for i, rule in enumerate(now):
            text = {"move": f"{_group(rule)} to {_bin(rule.bin)}",
                    "leave": f"Leave {_group(rule).lower()} alone",
                    "inspect": f"Only check {_group(rule).lower()}"}[rule.action]
            steps.append(f"Then: {text[0].lower()}{text[1:]}" if number and not i else text)
    if not any(r.rest or not (r.colors or r.shapes or r.quality or r.where or r.count)
               for r in rules):
        steps.append("Leave everything else where it is")
    if limit:
        steps.append(f"Stop after {limit:g} seconds")
    return steps


def _bin(name: str | None) -> str:
    return "Reject" if name == "reject" else str(name)


def _group(rule: Rule) -> str:
    """The parts that a rule is about, such as "Good blue parts on the belt"."""
    if rule.rest:
        return "Everything else"
    shapes = " and ".join(f"{shape}s" for shape in sorted(rule.shapes)) or "parts"
    words = [str(rule.count) if rule.count else "", rule.quality or "",
             " and ".join(sorted(rule.colors)), shapes,
             f"on the {rule.where}" if rule.where else ""]
    text = " ".join(word for word in words if word)
    if rule.count == 1:
        text = text.replace("parts", "part").replace("cubes", "cube").replace(
            "cylinders", "cylinder")
    return "All parts" if text == "parts" else text[0].upper() + text[1:]


def _reason(rule: Rule, part: JobPart) -> str:
    """Why a rule applies to a part, such as "It is good and blue"."""
    if rule.rest:
        return "No other part of your instruction is about it"
    said = ["good" if part.defect == "none" else "damaged"] if rule.quality else []
    said += [part.color] if rule.colors else []
    said += [f"a {part.shape}"] if rule.shapes else []
    said += [f"on the {rule.where}"] if rule.where else []
    return f"It is {' and '.join(said)}" if said else "You asked for all parts"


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
        try:
            self._rules, limit = _read(instruction)
        except Refused as refusal:
            toolbox.call("report", {"refused": True, "summary": str(refusal)})
            return None
        self._toolbox, self._step = toolbox, 0
        cell = toolbox.robot.cell
        end = cell.time + limit if limit else float("inf")
        last_step = max(r.step for r in self._rules)
        last_new, known = cell.time, 0
        aside = False  # whether the arm is out of the overhead camera's view
        while cell.time < end:
            toolbox.call("look", why="To see where every part is.")
            if len(toolbox.parts) > known:
                last_new, known = cell.time, len(toolbox.parts)
            if self._do_one():
                aside = False
                continue
            if not aside:  # nothing to do, but the arm may hide a new part
                toolbox.call("home", why="So that the overhead camera can see the whole table.")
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
        toolbox.call("report", {"refused": False, "summary": self._summary()},
                     why="Every part it has seen is done, or is not part of the instruction.")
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
            if isinstance(rule, str):  # "inspect"
                return self._try_inspect(part)
            if rule is None:
                if self._step == max(r.step for r in self._rules):
                    toolbox.call("skip", {"part_id": part.id, "reason": "not asked for"},
                                 why="Your instruction is not about a part like this.")
                continue
            if rule.action != "move":
                reason = "asked to leave it" if rule.action == "leave" else "only to be inspected"
                toolbox.call("skip", {"part_id": part.id, "reason": reason},
                             why=f"{_reason(rule, part)}, and you asked to "
                                 f"{'leave' if rule.action == 'leave' else 'only check'} those.")
                continue
            if rule.step > self._step:
                continue
            why = f"{_reason(rule, part)}, so it goes to {_bin(rule.bin)}."
            result = toolbox.call("pick", {"part_id": part.id}, why)
            if result["ok"] and toolbox.call("place", {"bin": rule.bin}, why)["ok"]:
                rule.done += 1
            elif result.get("error") == "too_late":
                continue  # it stops at the end of the belt; meanwhile, do another one
            return True
        return False

    def _try_inspect(self, part: JobPart) -> bool:
        result = self._toolbox.call(
            "inspect", {"part_id": part.id},
            "What happens to this part depends on whether it is damaged."
            if any(rule.quality for rule in self._rules) else "You asked to have it checked.")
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
