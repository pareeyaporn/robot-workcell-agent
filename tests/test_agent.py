"""The tools, the job memory, the offline planner, and the AI planner with a stand-in model."""

import json
from types import SimpleNamespace as Fake

import pytest

from workcell import ai_planner, offline_planner, tools
from workcell.ai import AIError, AIInspector
from workcell.ai_planner import AIPlanner
from workcell.bench import INSTRUCTIONS, run_instruction
from workcell.inspection import InspectionError
from workcell.log import EventLog
from workcell.offline_planner import (
    NotUnderstood,
    OfflinePlanner,
    explain_plan,
    parse_instruction,
)
from workcell.scene import Workcell
from workcell.skills import Robot, SkillResult
from workcell.tools import TOOLS, Toolbox, run_job


def robot(seed=0, parts=3, **kwargs):
    return Robot(Workcell(seed, parts, belt=False), **kwargs)


# --- understanding --------------------------------------------------------------------


def test_reads_a_combined_instruction():
    rules, limit = parse_instruction(
        "Good blue circles to B, damaged anything to reject, leave green parts")
    assert limit is None
    good, damaged, leave = rules
    assert (good.colors, good.shapes, good.quality, good.bin) == (
        {"blue"}, {"cylinder"}, "good", "B")
    assert (damaged.colors, damaged.quality, damaged.bin) == (set(), "damaged", "reject")
    assert (leave.action, leave.colors) == ("leave", {"green"})


def test_reads_counts_order_time_and_pronouns():
    rules, _ = parse_instruction("move two red parts, then all blue ones to B")
    assert [(r.count, r.step, r.bin) for r in rules] == [(2, 0, "B"), (None, 1, "B")]
    rules, _ = parse_instruction("take the red cubes and put them in the green bin")
    assert [(set(r.colors), set(r.shapes), r.bin) for r in rules] == [({"red"}, {"cube"}, "B")]
    rules, limit = parse_instruction("everything on the belt for the next 60 seconds goes to A")
    assert (limit, rules[0].where, rules[0].bin) == (60, "belt", "A")


def said(text):
    """What the offline planner understands, in its own words, without the usual first steps."""
    usual = ("Look over", "Check parts", "Leave everything else")
    return [step for step in explain_plan(text) if not step.startswith(usual)]


@pytest.mark.parametrize("text, meaning", [
    # exceptions
    ("everything but the blue ones to A", ["All parts except blue parts to A"]),
    ("reject the damaged parts, except for green cubes",
     ["Damaged parts except green cubes to Reject"]),
    ("put the cubes that are not red in B", ["Cubes except red parts to B"]),
    # conditions
    ("put the red cubes in A if they are good, and in B if they are damaged",
     ["Damaged red cubes to B", "Good red cubes to A"]),
    ("cylinders to A, unless they are cracked, then they go to reject",
     ["Damaged cylinders to Reject", "Good cylinders to A"]),
    ("if a cube is damaged reject it, otherwise put it in B",
     ["Damaged cubes to Reject", "Good cubes to B"]),
    ("all cubes to A, damaged or not", ["Cubes to A"]),
    # what was said before
    ("check the green parts. The good ones go to A, the bad ones to reject",
     ["Damaged green parts to Reject", "Good green parts to A", "Only check green parts"]),
    ("the good parts: cubes to A and cylinders to B", ["Good cubes to A", "Good cylinders to B"]),
    ("red and green cubes to A", ["Red cubes to A", "Green cubes to A"]),
    ("the red ones and the green cubes to A", ["Green cubes to A", "Red parts to A"]),
    # counting and order
    ("half a dozen parts to B", ["6 parts to B"]),
    ("a couple of red ones to A and a blue cube to B", ["1 blue cube to B", "2 red parts to A"]),
    ("one of each color in A", ["1 red part to A", "1 blue part to A", "1 green part to A"]),
    ("reject the damaged parts first. After that put two good ones in A",
     ["Damaged parts to Reject", "Then: 2 good parts to A"]),
    # the belt
    ("whatever comes down the belt goes to B", ["Parts on the belt to B"]),
    ("clear the belt into A", ["Parts on the belt to A"]),
    ("let the green parts pass and put the rest in A",
     ["Leave green parts alone", "Everything else to A"]),
    # keeping and asking
    ("keep the good ones in A and scrap the broken ones",
     ["Damaged parts to Reject", "Good parts to A"]),
    ("tell me which cubes are damaged", ["Only check cubes"]),
    ("check if the red parts are damaged", ["Only check red parts"]),
])
def test_reads_exceptions_conditions_and_what_was_said_before(text, meaning):
    assert said(text) == meaning


@pytest.mark.parametrize("text", [
    "sort the yellow parts into A", "pick up the red parts", "put the heavy parts in B", "hello",
    "red parts except heavy ones to A", "red parts to A or B", "leave the red parts in A",
    "do not move red parts to A",
    "unless they are damaged, leave the parts", "put the red ones in A if there are any",
    "if the cubes are damaged put the cylinders in A", "everything except the last one to A",
    "good damaged parts to A", "good blue circles damaged anything to reject",
])
def test_does_not_guess(text):
    with pytest.raises(NotUnderstood):
        parse_instruction(text)


@pytest.mark.parametrize("text", ["throw the red part to the operator",
                                  "put the bin on the robot", "drop all parts on the floor"])
def test_refuses_unsafe_requests_without_moving(text):
    arm = robot()
    before = arm.cell.data.qpos[:7].copy()
    result = run_job(OfflinePlanner(), text, arm)
    assert result.refused and result.steps == 1
    assert (arm.cell.data.qpos[:7] == before).all()


# --- tools ----------------------------------------------------------------------------


def test_bad_calls_are_answered_not_raised():
    tools = Toolbox(robot())
    for name, arguments in [("fly", {}), ("pick", {}), ("place", {"bin": "C"}),
                            ("wait", {"seconds": 1e9}), ("pick", {"part_id": 3})]:
        assert tools.call(name, arguments)["error"] == "bad_call"
    assert tools.call("pick", {"part_id": "p99"})["error"] == "unknown_part"


def test_job_memory_and_event_log(tmp_path):
    path = tmp_path / "job.jsonl"
    tools = Toolbox(robot(), EventLog(path))
    first = tools.call("look")["parts"][0]["id"]
    tools.call("inspect", {"part_id": first})
    tools.call("pick", {"part_id": first})
    assert tools.parts[first].status == "held"
    tools.call("place", {"bin": "B"})
    memory = {p["id"]: p for p in tools.job()}
    assert (memory[first]["status"], memory[first]["bin"]) == ("done", "B")
    assert sorted(p["status"] for p in memory.values()) == ["done", "todo", "todo"]
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert [e["tool"] for e in events] == ["look", "inspect", "pick", "place"]
    assert all(e["result"]["ok"] for e in events)
    assert (tmp_path / events[1]["image"]).exists()


def test_planners_never_read_the_truth():
    for module in (tools, offline_planner, ai_planner):
        source = open(module.__file__).read()
        assert "truth_" not in source and "scripted" not in source


# --- offline planner ------------------------------------------------------------------


@pytest.mark.parametrize("number", range(len(INSTRUCTIONS)))
def test_offline_planner_follows_instructions(number):
    """The same ten instructions that the AI planner is scored on."""
    result, problems = run_instruction(OfflinePlanner(), INSTRUCTIONS[number], 5000 + number)
    print(f"\n{INSTRUCTIONS[number].text}: {result.summary}")
    assert not problems and result.ok


# --- AI planner, with a stand-in for the model ----------------------------------------


class FakeModel:
    """Answers with prepared turns: a list of (tool, arguments), a string, or an exception."""

    def __init__(self, *turns):
        self.turns, self.requests = list(turns), []
        self.beta = Fake(messages=Fake(create=self._create))

    def _create(self, **request):
        self.requests.append(json.loads(json.dumps(request, default=lambda o: vars(o))))
        turn = self.turns.pop(0) if self.turns else []
        if isinstance(turn, str):
            content, stop = [Fake(type="text", text=turn)], "end_turn"
        else:
            content = [Fake(type="tool_use", id=f"t{len(self.requests)}_{i}", name=n, input=a)
                       for i, (n, a) in enumerate(turn)]
            stop = "tool_use" if content else "refusal"
        usage = Fake(input_tokens=100, output_tokens=10, cache_read_input_tokens=None,
                     cache_creation_input_tokens=0)
        return Fake(content=content, stop_reason=stop, model=request["model"], usage=usage)


REPORT = ("report", {"summary": "Done.", "refused": False})


def fake_planner(*turns, **kwargs):
    return AIPlanner(FakeModel(*turns), model="test-model", effort="low", **kwargs)


def test_ai_planner_runs_tools_and_gets_the_job_memory():
    planner = fake_planner([("look", {})], [("pick", {"part_id": "p1"}), ("place", {"bin": "A"})],
                         [REPORT])
    result = run_job(planner, "one part to A", robot())
    assert result.ok and result.summary == "Done."
    assert [p["status"] for p in result.parts].count("done") == 1
    assert result.tokens["input"] == 300
    last = planner._client.requests[-1]
    assert last["tools"] == TOOLS and last["messages"][0]["content"] == "one part to A"
    *results, memory = last["messages"][-1]["content"]
    assert [r["type"] for r in results] == ["tool_result"] * 2  # all answered together
    assert '"status": "done"' in memory["text"]


def test_ai_planner_only_adds_to_the_conversation():
    planner = fake_planner([("look", {})], [("home", {})], [REPORT])
    run_job(planner, "look around", robot())
    sent = [r["messages"] for r in planner._client.requests]
    for earlier, later in zip(sent, sent[1:]):
        assert later[: len(earlier)] == earlier


def test_ai_planner_stops():
    result = run_job(fake_planner(*[[("look", {})]] * 9, max_steps=3), "loop", robot())
    assert not result.ok and "limit of 3 steps" in result.summary and result.steps == 3
    result = run_job(fake_planner([]), "stop", robot())
    assert not result.ok and "refusal" in result.summary


def test_simulation_keeps_running_while_the_ai_thinks():
    import time

    arm = robot()
    before = arm.cell.time
    assert arm.while_running(lambda: time.sleep(0.5) or "answer") == "answer"
    assert arm.cell.time - before == pytest.approx(0.5, abs=0.2)
    assert arm.thinking_seconds == pytest.approx(0.5, abs=0.2)


def test_ai_inspector():
    verdict = {"defect": True, "type": "crack", "confidence": 0.9, "reason": "a dark line"}
    model = FakeModel(json.dumps(verdict), "not json")
    arm = robot(inspector=AIInspector(model, "test-model"))
    part = arm.look().details["parts"][0]["id"]
    result = arm.inspect(part)
    assert result.ok and result.details["type"] == "crack"
    assert model.requests[0]["messages"][0]["content"][0]["type"] == "image"
    result = arm.inspect(part)
    assert not result.ok and result.error == "inspection_failed"
    with pytest.raises(InspectionError):
        arm.inspector(arm.close_up)  # the stand-in has no more answers: a refusal


@pytest.mark.parametrize(("same", "then"), [(True, "scratch"), (False, None)])
def test_a_dropped_part_stays_damaged_if_it_is_surely_the_same(same, then):
    """It can land with the damage facing down."""
    box = Toolbox(robot())
    box.call("look")
    part = next(iter(box.parts.values()))
    part.defect = "scratch"
    seen = {**box.seen[part.id], "refound": True, **({"same_part": True} if same else {})}
    box.robot.look = lambda: SkillResult(True, details={"parts": [seen]})
    box.call("look")
    assert part.defect == then
    part.defect = "none"  # but a good part can have been damaged by the fall
    box.call("look")
    assert part.defect is None


def test_the_clean_side_of_a_dropped_part_does_not_hide_its_damage():
    box = Toolbox(robot())
    box.call("look")
    part = next(iter(box.parts.values()))
    fine = {"defect": False, "type": "none", "confidence": 0.9}
    box.robot.inspect = lambda part_id: SkillResult(True, details=dict(fine))
    part.defect, part.turned = "chip", True
    assert box.call("inspect", {"part_id": part.id})["known_damage"] == "chip"
    assert part.defect == "chip"
    # If it was not moved, the second look is at the same side, and may correct the first.
    assert "known_damage" not in box.call("inspect", {"part_id": part.id})
    assert part.defect == "none"


def test_the_ai_shows_its_plan_and_then_keeps_to_it():
    model = FakeModel(json.dumps({"steps": ["Look", " ", "Red ones to A"], "refusal": ""}))
    plan = ai_planner.preview("tidy up", model, "test-model", "low")
    assert plan == ["Look", "Red ones to A"] and len(model.requests) == 1
    assert "tools" not in model.requests[0]  # so it cannot move anything
    planner = fake_planner([REPORT], agreed=plan)
    assert run_job(planner, "tidy up", robot()).ok
    first = planner._client.requests[0]["messages"][0]["content"]
    assert first.startswith("tidy up") and "- Red ones to A" in first


def test_the_ai_can_refuse_or_fail_to_plan():
    no = FakeModel(json.dumps({"steps": [], "refusal": "It could hurt someone."}))
    with pytest.raises(offline_planner.Refused, match="hurt"):
        ai_planner.preview("throw it", no, "test-model")
    for bad in ("not json", "{}", json.dumps({"steps": [], "refusal": ""})):
        with pytest.raises(AIError):
            ai_planner.preview("tidy up", FakeModel(bad), "test-model")


@pytest.mark.parametrize("text, plan", [
    ("put the blue in A and green in B, reject the defects",
     ["Damaged parts to Reject", "Blue parts to A", "Green parts to B"]),
    ("parts with no defects to A, the others to reject",
     ["Good parts to A", "Everything else to Reject"]),
    ("defect-free parts to A", ["Good parts to A"]),
    ("green parts with defects to reject", ["Damaged green parts to Reject"]),
    ("check all parts for defects", ["Only check all parts"]),
    ("check everything for cracks, chips and scratches", ["Only check all parts"]),
    ("flawed parts and parts with a dent to reject", ["Damaged parts to Reject"] * 2),
    ("scratch-free parts to B", ["Good parts to B"]),
    ("grab the ok cubes and transfer them to A", ["Good cubes to A"]),
])
def test_understands_defects(text, plan):
    said = offline_planner.explain_plan(text)
    assert [line for line in said if line in plan] == plan


@pytest.mark.parametrize("text", ["no defects in A", "not the defects to A", "damage the red parts",
                                  "scratch the red parts", "drop two chips in A",
                                  "scratched parts to A, chipped parts to B"])
def test_does_not_guess_about_defects(text):
    with pytest.raises(NotUnderstood):
        parse_instruction(text)


def test_a_part_that_others_stood_in_the_way_of_gets_one_more_try():
    """From a belt job that failed: at the end the part stood free, but was already given up."""
    cell = Workcell(3, 3, belt=False)
    robot, pick, tried = Robot(cell), Robot.pick_part, []

    def jammed(part_id):
        tried.append(part_id)
        if part_id == tried[0] and tried.count(part_id) <= 3:
            return SkillResult(False, "part_in_the_way", {"message": "look again"})
        return pick(robot, part_id)

    robot.pick_part = jammed
    result = run_job(OfflinePlanner(), "put all parts in A", robot, EventLog())
    assert result.ok and result.tally["in_bins"] == {"A": 3} and tried.count(tried[0]) == 4
    cell.close()
