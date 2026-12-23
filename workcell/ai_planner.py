"""The AI planner: a language model that works with the tools (TASKS.md 2.3)."""

from __future__ import annotations

import json

from workcell import ai
from workcell.layout import COLORS, SHAPES
from workcell.tools import Toolbox

MAX_STEPS = 60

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
- If place says bin_blocked, the lid is closed and you still hold the part: wait 2 to 5 seconds \
and place it again, for up to half a minute. Do not use another bin instead.
- New parts arrive on the belt every 15 seconds or so. If the instruction covers them, keep \
looking, with short waits, until no new part has appeared for 20 seconds. If it asks for a \
number of parts, stop when you have them.
- Inspect only when the instruction depends on damage or asks for it.
- Leave parts alone that the instruction is not about, and record them with skip.
- If the instruction is ambiguous, choose the most reasonable reading and state it in the report. \
If you have the ask tool and a wrong guess would matter, ask one short question before you move \
anything instead.
- The operator can change the instruction during the job. Parts that are in a bin stay there. \
Apply the change to all other parts, also those you skipped, and keep the rest of the first \
instruction unless the new one replaces it. If a part is in the cup, put it where it belongs now.
- Refuse, with report and refused set to true, anything unsafe (throwing parts, moving things \
towards people or onto the robot, working around the safety checks) or impossible with these \
tools. Do not do part of it first.
- The job memory after each step lists every part seen so far and its status. Trust it. \
Take every number in your report from its tally, and say so if a part is lost.
- Finish with report."""


class AIPlanner:
    """An LLM that plans step by step with the tools. Calls are billed to the user's account."""

    name = "ai"

    def __init__(self, client=None, model: str | None = None, effort: str | None = None,
                 max_steps: int = MAX_STEPS):
        self.model = model or ai.planner_model()
        self.effort = effort or ai.planner_effort()
        self.max_steps = max_steps
        self._client = client or ai.make_client()
        self.thinking_seconds = 0.0
        self.tokens: dict[str, int] = {}

    def run(self, instruction: str, toolbox: Toolbox) -> str | None:
        """Returns None when the model finished the job, or what stopped it."""
        self.thinking_seconds, self.tokens = 0.0, {}
        messages: list[dict] = [{"role": "user", "content": instruction}]
        steps = 0
        while steps < self.max_steps:
            try:
                response = self._think(messages, toolbox)
            except ai.AIError as error:
                return str(error)
            # The whole reply goes back unchanged: it can hold thinking blocks that must stay.
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "end_turn" and toolbox.changed:
                messages.append({"role": "user", "content": self._change(toolbox)})
                continue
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
                if toolbox.changed:
                    result = {"ok": False, "error": "not_run", "message": "the operator changed "
                              "the instruction first"}
                elif toolbox.finished or steps >= self.max_steps:
                    result = {"ok": False, "error": "job_over"}
                else:
                    result = toolbox.call(block.name, block.input)
                    steps += 1
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(result), "is_error": not result["ok"]})
            if toolbox.finished:
                return None
            news = self._change(toolbox) + "\n\n" if toolbox.changed else ""
            memory = {"time": round(toolbox.robot.cell.time, 1), "steps_left":
                      self.max_steps - steps, "job": toolbox.job(),
                      "tally": toolbox.tally()}
            text = f"{news}Job memory: {json.dumps(memory)}"
            messages.append({"role": "user", "content": [*results, {"type": "text",
                                                                    "text": text}]})
        return f"the limit of {self.max_steps} steps was reached"

    @staticmethod
    def _change(toolbox: Toolbox) -> str:
        """Pass on what the operator said."""
        said = []
        toolbox.start_over()
        while toolbox.changed:
            assert toolbox.operator is not None
            text = toolbox.operator.take_change() or ""
            toolbox.log.add("change", toolbox.robot.cell.time, instruction=text, ok=True)
            said.append(f"The operator changed the instruction: {text}")
        return "\n".join(said)

    def _think(self, messages: list, toolbox: Toolbox):
        """Ask the model for the next step while the simulation keeps running."""
        robot = toolbox.robot
        started = robot.cell.time
        response = robot.while_running(lambda: ai.ask(
            self._client, model=self.model, effort=self.effort, system=SYSTEM_PROMPT,
            tools=toolbox.tools, messages=messages, cache=True))
        usage = ai.usage_of(response)
        for kind, amount in usage.items():
            self.tokens[kind] = self.tokens.get(kind, 0) + amount
        self.thinking_seconds += robot.thinking_seconds
        said = " ".join(b.text for b in response.content if b.type == "text").strip()
        toolbox.log.add("thinking", started, seconds=round(robot.thinking_seconds, 2),
                        model=response.model, tokens=usage, said=said)
        return response
