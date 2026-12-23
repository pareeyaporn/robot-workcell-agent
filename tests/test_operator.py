"""Changing the instruction during a job, and one short question when it is unclear (3.4)."""

import json
from types import SimpleNamespace

import pytest

from workcell.ai_planner import AIPlanner
from workcell.log import EventLog
from workcell.mission import follow
from workcell.offline_planner import (
    OfflinePlanner,
    Refused,
    Unclear,
    change_plan,
    explain_plan,
    parse_instruction,
)
from workcell.offline_planner import _describe as describe
from workcell.operator import Operator
from workcell.routines import Routines
from workcell.scene import Workcell
from workcell.skills import Robot
from workcell.tools import run_job


def changed(first, text):
    return describe(*change_plan(parse_instruction(first)[0], text))


@pytest.mark.parametrize("text", ["actually, put those in B", "put the red ones in B",
                                  "no wait, red to B instead", "Move them to bin B."])
def test_a_change_moves_the_same_parts_elsewhere(text):
    assert changed("put the red parts in A", text)[0] == "Red parts to B"


def test_also_adds_and_instead_replaces():
    first = "put the red parts in A"
    assert changed(first, "also green to B")[:2] == ["Red parts to A", "Green parts to B"]
    assert changed(first, "green to B instead")[0] == "Green parts to B"
    assert changed(first, "leave the cubes")[:2] == ["Leave cubes alone", "Red parts to A"]


def test_asks_when_a_wrong_guess_would_matter():
    with pytest.raises(Unclear) as unclear:
        changed("put the red parts in A", "put the green ones in B")
    both, only = unclear.value.answers.values()
    assert len(changed("put the red parts in A", both)) == 3
    assert changed("put the red parts in A", only)[0] == "Green parts to B"
    with pytest.raises(Unclear, match="which parts") as unclear:
        changed("good blue parts to B, damaged to reject", "put those in A")
    assert list(unclear.value.answers) == ["Good blue parts", "Damaged parts"]
    with pytest.raises(Refused, match="hurt someone"):
        changed("put the red parts in A", "throw them at the operator")


@pytest.mark.parametrize("text", ["move the red parts", "put them in A",
                                  "take two cubes, leave the green ones"])
def test_every_answer_is_a_clear_instruction(text):
    with pytest.raises(Unclear) as unclear:
        explain_plan(text)
    plans = [explain_plan(answer) for answer in unclear.value.answers.values()]
    assert len({str(plan) for plan in plans}) == len(plans) >= 3


class Person(Operator):
    """Says something when a condition first holds, and gives the same answer to any question."""

    def __init__(self, text=None, when=lambda event: False, reply=None):
        super().__init__()
        self._text, self._when, self._reply = text, when, reply

    def on_event(self, event):
        if self._text and self._when(event):
            text, self._text = self._text, None
            self.change(text)

    def ask(self, question, options, why=""):
        super().ask(question, options, why)
        if self._reply:
            self.answer(self._reply)


def run(person, instruction, seed=3, n_parts=5, planner=None):
    cell = Workcell(seed, n_parts, belt=False)
    log = EventLog(on_event=person.on_event)
    result = run_job(planner or OfflinePlanner(), instruction, Robot(cell), log, person)
    where = {name: cell.truth_bin_of(name) for name in cell.truth_parts}
    colors = {name: part.color for name, part in cell.truth_parts.items()}
    cell.close()
    return result, follow(log.events), where, colors


def tool(name):
    return lambda event: event.get("tool") == name and event["result"]["ok"]


def test_the_part_in_the_cup_goes_to_the_new_bin():
    person = Person("actually, put those in B", when=tool("pick"))
    result, board, where, _ = run(person, "put all parts in A")
    assert result.ok and set(where.values()) == {"B"}
    assert [s.text for s in board.steps].count("New instruction") == 1


def test_parts_already_in_a_bin_stay_there():
    person = Person("actually, put those in B", when=tool("place"))
    result, _, where, _ = run(person, "put all parts in A")
    assert result.ok and sorted(where.values()) == ["A", "B", "B", "B", "B"]


def test_a_part_that_was_left_can_be_wanted_after_all():
    person = Person("also put everything else in B", when=tool("home"))
    result, _, where, colors = run(person, "put the red parts in A")
    assert result.ok and "red" in colors.values() and set(colors.values()) != {"red"}
    assert all(where[name] == ("A" if color == "red" else "B") for name, color in colors.items())


def test_goes_on_as_before_after_a_change_it_cannot_follow():
    person = Person("dance", when=tool("pick"))
    result, board, where, _ = run(person, "put all parts in A")
    assert result.ok and set(where.values()) == {"A"}
    (step,) = [s for s in board.steps if s.kind == "change"]
    assert step.mark == "failed" and "going on as before" in step.detail


def test_asks_and_uses_the_answer():
    result, board, where, _ = run(Person(reply="Reject"), "move all parts", n_parts=2)
    assert result.ok and set(where.values()) == {"reject"}
    assert "You answered: Reject" in [s.text for s in board.steps]


def test_does_nothing_without_an_answer():
    result, _, where, _ = run(Person(), "move all parts", n_parts=2)
    assert result.refused and set(where.values()) == {None} and result.seconds >= 60


class Script:
    """Stands in for the AI: gives one prepared reply after another."""

    def __init__(self, *replies):
        self._replies, self.requests = list(replies), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **request):
        self.requests.append({**request, "messages": list(request["messages"])})
        calls = self._replies.pop(0)
        content = [SimpleNamespace(type="tool_use", id=f"t{i}", name=name, input=given)
                   for i, (name, given) in enumerate(calls)]
        usage = SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                                cache_creation_input_tokens=0)
        return SimpleNamespace(content=content, stop_reason="tool_use", usage=usage, model="fake")


def test_the_ai_hears_a_change_before_its_next_step():
    model = Script([("look", {})], [("pick", {"part_id": "p1"}), ("place", {"bin": "A"})],
                   [("place", {"bin": "B"})], [("report", {"summary": "Done.", "refused": False})])
    person = Person("actually, put it in B", when=tool("pick"))
    result, _, where, _ = run(person, "put one part in A", n_parts=1,
                              planner=AIPlanner(model, "fake"))
    assert result.ok and set(where.values()) == {"B"}
    results = model.requests[2]["messages"][-1]["content"]
    assert json.loads(results[1]["content"])["error"] == "not_run"
    assert "actually, put it in B" in results[-1]["text"]


def test_the_ai_can_ask_only_if_someone_is_there():
    report = ("report", {"summary": "Nothing to do.", "refused": True})
    question = ("ask", {"question": "Which bin?", "options": ["A", "B"]})
    model = Script([question], [question], [report])
    run(Person(reply="B"), "tidy up", n_parts=1, planner=AIPlanner(model, "fake"))
    answers = [json.loads(r["messages"][-1]["content"][0]["content"]) for r in model.requests[1:]]
    assert answers[0] == {"ok": True, "answer": "B"}
    assert answers[1]["error"] == "no_more_questions"
    assert "ask" in [t["name"] for t in model.requests[0]["tools"]]
    alone = Script([report])
    cell = Workcell(3, 1, belt=False)
    run_job(AIPlanner(alone, "fake"), "tidy up", Robot(cell))
    cell.close()
    assert "ask" not in [t["name"] for t in alone.requests[0]["tools"]]


def test_routines_are_kept(tmp_path):
    path = tmp_path / "routines.json"
    routines = Routines(path)
    routines.save("put the red parts in A", False)
    routines.save("tidy up", True)
    routines.save("put the red parts in A", False)
    assert [r["text"] for r in Routines(path).all] == ["put the red parts in A", "tidy up"]
    routines.forget("tidy up")
    assert Routines(path).all == [{"text": "put the red parts in A", "ai": False}]
    for number in range(11):
        routines.save(f"put {number} parts in A", False)
    with pytest.raises(ValueError, match="room for 12"):
        routines.save("one more", False)
    path.write_text("{broken")
    assert Routines(path).all == [] and (tmp_path / "routines.unreadable.json").exists()
