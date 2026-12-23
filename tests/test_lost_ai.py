"""When the AI cannot be reached during a job, and stopping in every phase (TASKS.md 3.4)."""

import anthropic
import httpx2
import numpy as np
import pytest

from workcell import ai
from workcell.ai_planner import AIPlanner
from workcell.inspection import check_close_up
from workcell.log import EventLog
from workcell.mission import follow
from workcell.offline_planner import OfflinePlanner
from workcell.operator import Operator
from workcell.scene import Workcell
from workcell.skills import Robot, Stopped
from workcell.tools import YES_FINISH, run_job

NO_CREDIT = "Your credit balance is too low to access the Anthropic API."
LOOK, PICK, TO_A = ("look", {}), ("pick", {"part_id": "p1"}), ("place", {"bin": "A"})


def refusal(status=400, message=NO_CREDIT, kind="invalid_request_error", code=None):
    """An error as the real client raises it, from an answer that never left this computer."""
    error = {"type": kind, "message": message} | (
        {"details": {"error_code": code}} if code else {})

    def answer(request):
        return httpx2.Response(status, json={"type": "error", "error": error}, request=request)

    client = anthropic.Anthropic(api_key="test", max_retries=0, http_client=httpx2.Client(
        transport=httpx2.MockTransport(answer)))
    with pytest.raises(anthropic.APIStatusError) as caught:
        client.beta.messages.create(model="m", max_tokens=1,
                                    messages=[{"role": "user", "content": "x"}])
    return caught.value


class Model:
    """Gives prepared tool calls, and then fails for good."""

    def __init__(self, error, *turns):
        self._error, self._turns = error, list(turns)
        self.beta = self.messages = self

    def create(self, **request):
        if not self._turns:
            raise self._error
        content = [_Block(type="tool_use", id=f"t{i}", name=name, input=given)
                   for i, (name, given) in enumerate(self._turns.pop(0))]
        usage = _Block(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                       cache_creation_input_tokens=0)
        return _Block(content=content, stop_reason="tool_use", usage=usage, model="fake")


class _Block:
    def __init__(self, **values):
        self.__dict__.update(values)


class Person(Operator):
    def __init__(self, reply):
        super().__init__()
        self._reply, self.asked = reply, []

    def ask(self, question, options, why=""):
        super().ask(question, options, why)
        self.asked.append(question)
        self.answer(self._reply)


def job(instruction, *turns, person=None, belt=False, n_parts=3, error=None):
    cell = Workcell(3, n_parts, belt=belt)
    robot = Robot(cell, inspector=lambda image: pytest.fail("the AI inspector was used"))
    log = EventLog()
    planner = AIPlanner(Model(error or refusal(), *turns), "fake")
    result = run_job(planner, instruction, robot, log, person, backup=OfflinePlanner())
    return result, follow(log.events), cell, robot


@pytest.mark.parametrize("error, said", [
    (lambda: refusal(), "credit has run out"),
    (lambda: refusal(402, "Payment required", "billing_error"), "credit has run out"),
    (lambda: refusal(429, "You have reached your API usage limits", "rate_limit_error",
                     "enforced_spend_limit_reached"), "spending limit"),
    (lambda: refusal(429, "Slow down", "rate_limit_error"), "too many AI requests"),
    (lambda: refusal(401, "Bad key", "authentication_error"), "key or sign-in"),
    (lambda: refusal(529, "Overloaded", "overloaded_error"), "too busy"),
    (lambda: anthropic.APIConnectionError(request=httpx2.Request("POST", "http://x")),
     "internet connection"),
    (lambda: anthropic.APITimeoutError(request=httpx2.Request("POST", "http://x")), "too long"),
])
def test_says_why_in_plain_words(error, said):
    with pytest.raises(ai.AIError, match=said):
        ai.ask(Model(error()), model="m", effort="low", messages=[], system="")


def test_a_held_part_is_put_down_when_the_ai_is_lost():
    result, board, cell, robot = job("put all parts in A", [LOOK], [PICK])
    assert not result.ok and "credit has run out" in result.summary
    assert "No part is in a bin yet. Still to do: " in result.summary
    assert not cell.attached and board.held is None
    assert {cell.truth_bin_of(n) for n in cell.truth_parts} == {None}
    assert all(cell.data.joint(f"{n}_free").qpos[2] == pytest.approx(0.02, abs=0.003)
               for n in cell.truth_parts)  # standing on the table, not on another part
    found = {p["id"]: p for p in robot.look().details["parts"]}
    assert set(found) == {"p1", "p2", "p3"} and "refound" not in found["p1"]
    cell.close()


def test_the_free_planner_finishes_the_job():
    person = Person(YES_FINISH)
    result, board, cell, robot = job("put all parts in A", [LOOK], [PICK, TO_A],
                                     [("pick", {"part_id": "p2"})], person=person)
    assert result.ok and result.summary.startswith("Moved 3 to bin A")
    assert {cell.truth_bin_of(n) for n in cell.truth_parts} == {"A"}
    assert person.asked == ["Your AI credit has run out. Should the free planner finish the job?"]
    assert "The free planner took over" in [s.text for s in board.steps]
    assert board.state == "done" and robot.inspector is check_close_up
    cell.close()


def test_what_the_ai_already_did_counts():
    result, _, cell, _ = job("put two parts in A", [LOOK], [PICK, TO_A], person=Person(YES_FINISH))
    assert result.ok
    assert [cell.truth_bin_of(n) for n in cell.truth_parts].count("A") == 2
    cell.close()


def test_nothing_more_happens_after_no():
    person = Person("No, stop here")
    result, board, cell, _ = job("put all parts in A", [LOOK], [PICK, TO_A], person=person)
    assert not result.ok and "Done: 1 in bin A. Still to do: " in result.summary
    assert board.state == "unfinished" and board.placed == 1
    cell.close()


def test_does_not_offer_what_the_free_planner_cannot_do():
    person = Person(YES_FINISH)
    result, _, cell, _ = job("sort by color", [LOOK], person=person)
    assert not person.asked and "does not understand this instruction" in result.summary
    cell.close()


def test_a_part_from_the_belt_is_put_on_the_table():
    cell = Workcell(3, 6, spawn_interval=6.0)
    robot = Robot(cell)
    robot.wait(30)
    part = max((p for p in robot.look().details["parts"] if p["on_belt"]), key=lambda p: p["y"])
    assert robot.pick_part(part["id"]).ok
    assert robot.put_back().ok and not cell.attached
    robot.home()  # out of the camera's view
    (found,) = [p for p in robot.look().details["parts"] if p["id"] == part["id"]]
    assert not found["on_belt"] and found["visible"]
    assert robot.pick_part(part["id"]).ok
    cell.close()


@pytest.mark.parametrize("phase, after", [
    ("look", 0.3), ("inspect", 1.0), ("pick", 1.0), ("place", 0.5), ("place", 3.0)],
    ids=["look", "inspect", "pick", "carry", "place"])
def test_stops_in_every_phase(phase, after):
    cell = Workcell(3, 3, belt=False)
    begun = []
    robot = Robot(cell, should_stop=lambda: bool(begun) and cell.time > begun[0] + after)
    log = EventLog(on_start=lambda tool, given: begun or tool != phase or begun.append(cell.time))
    with pytest.raises(Stopped):
        run_job(OfflinePlanner(), "good parts to A, damaged parts to reject", robot, log)
    assert cell.time < begun[0] + after + 0.6
    assert cell.attached == (phase == "place")  # it keeps hold of what it carries
    before = cell.joint_positions().copy()
    cell.run(0.5)
    assert np.abs(cell.joint_positions() - before).max() < 0.02
    cell.close()
