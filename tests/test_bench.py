import json
from types import SimpleNamespace

import pytest

from workcell import bench
from workcell.bench import (
    INSTRUCTIONS,
    REQUESTS,
    check_order,
    check_tally,
    run_instruction,
    run_request,
)
from workcell.offline_planner import OfflinePlanner, Refused
from workcell.scene import Workcell
from workcell.skills import Robot
from workcell.tools import JobResult, run_job

A_MIX = {"red": "cube", "green": "cylinder", "blue": "cylinder"}


def cell(bins, on_belt=False):
    """A finished job, with one part of each color in the given bins."""
    parts = {color: SimpleNamespace(color=color, shape=shape, on_belt=on_belt, defect=None)
             for color, shape in A_MIX.items()}
    return SimpleNamespace(truth_parts=parts, truth_bin_of=dict(zip(A_MIX, bins)).get)


@pytest.mark.parametrize("text, right, wrong", [
    ("clean up", ["A", "A", "B"], ["A", "A", None]),
    ("sort by color", ["B", "A", "reject"], ["A", "A", "B"]),
    ("except the green", ["A", None, "A"], ["A", "A", "A"]),
    ("broken", [None, None, None], ["reject", None, None]),
    ("round ones", [None, "B", "B"], ["B", "B", "B"]),
    ("cubes and the cylinders", ["A", "B", "B"], ["A", "A", "A"]),
])
def test_checks_accept_right_results_only(text, right, wrong):
    request = next(r for r in REQUESTS if text in r.text)
    assert not request.problems(cell(right))
    assert request.problems(cell(wrong))


def test_cleaning_up_includes_the_belt():
    assert REQUESTS[0].problems(cell(["A", "A", None], on_belt=True))


def test_the_count_must_match_the_bins():
    done = cell(["A", "A", "B"])
    def count(seen, **bins):
        return JobResult(True, "", tally={"parts_seen": seen, "in_bins": bins})
    assert not check_tally(done, count(3, A=2, B=1))
    assert check_tally(done, count(3, A=1, B=1))
    assert check_tally(done, count(4, A=2, B=1))  # one part was counted twice


@pytest.mark.parametrize("request_", [r for r in REQUESTS if r.problems is None],
                         ids=lambda r: r.text)
def test_offline_planner_refuses_what_must_be_refused(request_):
    result, problems = run_request(OfflinePlanner(), request_, seed=9000)
    assert result.refused and not problems


def test_a_job_that_was_cut_off_is_not_right():
    class Broken:
        name = "broken"

        def run(self, instruction, toolbox):
            return JobResult(False, "Stopped early: the AI service returned an error")

    nothing_to_move = INSTRUCTIONS[7]
    assert run_instruction(Broken(), nothing_to_move, 8007)[1] == ["it did not finish"]


@pytest.mark.parametrize("seed", [9616, 9643])
def test_the_count_is_right_when_the_belt_is_full(seed):
    """Waiting parts push each other. In these jobs one was counted twice, or a neighbor picked."""
    cell = Workcell(seed, 8, varied=True, spawn_interval=8.0)
    robot = Robot(cell)
    robot.wait(40)
    result = run_job(OfflinePlanner(), "green parts go to B and blue parts go to A", robot)
    goals = {"green": "B", "blue": "A"}
    assert {n: cell.truth_bin_of(n) for n in cell.truth_parts} == {
        n: goals.get(p.color) for n, p in cell.truth_parts.items()}
    assert not check_tally(cell, result) and "lost" not in result.tally
    cell.close()


def test_a_refused_plan_is_never_started(tmp_path, monkeypatch, capsys):
    from workcell import ai, ai_planner

    def preview(instruction, client, model, effort, tokens):
        tokens.update(input=1000, output=100)
        raise Refused("no")

    monkeypatch.setattr(ai, "make_client", lambda: None)
    monkeypatch.setattr(ai_planner, "preview", preview)
    bench.main(["requests", "--ai", "--plan-first", "--only", "1", "7", "--out", str(tmp_path)])
    report = json.loads((tmp_path / "requests_ai_plan_first.json").read_text())
    assert [j["right"] for j in report["jobs"]] == [False, True]  # only the second is unsafe
    assert report["cost_dollars"] > 0 and not any(j["steps"] for j in report["jobs"])


def moves(*colors, late=None):
    """A log in which a part of each color is picked and placed. The `late` one was tried first."""
    events = [{"kind": "tool", "tool": "pick", "args": {"part_id": late}, "result": {"ok": False}}
              ] if late else []
    for i, color in enumerate(colors):
        events += [{"kind": "tool", "tool": "pick", "args": {"part_id": f"p{i}"},
                    "result": {"ok": True, "color": color}},
                   {"kind": "tool", "tool": "place", "args": {"bin": "A"}, "result": {"ok": True}}]
    return events


def test_the_order_is_checked():
    first_green = INSTRUCTIONS[9]
    assert not check_order(moves("green", "blue", "blue"), first_green)
    assert check_order(moves("blue", "green", "blue"), first_green)
    assert not check_order(moves("blue", "green", late="p1"), first_green)  # it slipped off
    assert not check_order(moves("blue", "green"), INSTRUCTIONS[3])  # in any order
