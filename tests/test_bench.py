from types import SimpleNamespace

import pytest

from workcell.bench import INSTRUCTIONS, REQUESTS, run_instruction, run_request
from workcell.offline_planner import OfflinePlanner
from workcell.tools import JobResult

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
