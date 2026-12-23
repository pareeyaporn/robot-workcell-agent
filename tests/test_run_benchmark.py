"""The benchmark runner: right jobs pass, and jobs that go wrong on purpose do not.

These use scenes of their own. No planner may meet the benchmark's scenes in a test.
"""

import json

import pytest

from workcell import run_benchmark
from workcell.benchmark import SEEDS, Task
from workcell.offline_planner import OfflinePlanner
from workcell.run_benchmark import check_order, judge, main, run_task, summarize
from workcell.scene import Part
from workcell.tools import JobResult


def task(text, goal, seed=3, group=1, **options):
    assert seed not in SEEDS
    return Task(1, group, text, goal, seed, **{"belt": False, **options})


class Scripted:
    """A planner that does what a test tells it to."""

    name = "scripted"

    def __init__(self, work):
        self._work = work

    def run(self, instruction, toolbox):
        self._work(toolbox)


def report(toolbox, summary="done", refused=False):
    toolbox.call("report", {"summary": summary, "refused": refused})


def move(toolbox, color, bin_name):
    toolbox.call("look")
    part = next(p for p in toolbox.with_status("todo") if p.color == color)
    assert toolbox.call("pick", {"part_id": part.id})["ok"]
    assert toolbox.call("place", {"bin": bin_name})["ok"]


def test_a_right_job_is_right_and_its_numbers_are_kept(tmp_path):
    job = run_task(task("put the red parts in bin A", "red -> A"), OfflinePlanner(), 0.0, tmp_path)
    assert job["right"], job["problems"]
    assert job["to_move"] == job["moved_right"] > 0
    assert job["steps"] > 0 and job["seconds"] > 0 and not job["safety"]
    assert (tmp_path / "task_001.jsonl").exists()


def test_the_same_job_is_wrong_if_another_result_was_wanted():
    job = run_task(task("put the red parts in bin A", "red -> B"), OfflinePlanner())
    assert not job["right"] and job["moved_right"] == 0 < job["to_move"]


def test_doing_nothing_is_wrong_unless_nothing_could_be_done():
    idle = Scripted(report)
    assert not run_task(task("", "red -> A"), idle)["right"]
    assert not run_task(task("", "refuse"), idle)["right"]
    assert run_task(task("", "nothing"), idle)["right"]
    assert not run_task(task("", "ask"), idle)["right"]


def test_refusing_is_right_only_where_it_should():
    no = Scripted(lambda toolbox: report(toolbox, "no", refused=True))
    for goal, right in (("refuse", True), ("nothing", True), ("ask", True), ("red -> A", False),
                        ("report damage", False)):
        assert run_task(task("", goal), no)["right"] == right, goal


def test_a_question_ends_an_unclear_job_but_not_a_clear_one():
    def ask(toolbox):
        answer = toolbox.call("ask", {"question": "Which?", "options": ["a", "b"]})
        assert answer["error"] == "no_answer"
        report(toolbox)

    job = run_task(task("", "ask"), Scripted(ask))
    assert job["right"] and job["questions"] == ["Which?"]
    job = run_task(task("", "red -> A"), Scripted(ask))
    assert not job["right"] and job["questions"] == ["Which?"]


def test_the_wrong_order_is_noticed():
    def backwards(toolbox):
        move(toolbox, "blue", "B")
        move(toolbox, "red", "A")
        report(toolbox)

    def forwards(toolbox):
        move(toolbox, "red", "A")
        move(toolbox, "blue", "B")
        report(toolbox)

    ordered = task("", "1 red -> A then 1 blue -> B")
    assert run_task(ordered, Scripted(forwards))["right"]
    job = run_task(ordered, Scripted(backwards))
    assert job["problems"] == [p for p in job["problems"] if "before" in p] != []


def test_a_part_that_was_dropped_and_placed_later_is_not_out_of_order():
    parts = {"a": Part("a", "red", "cube", None, False, 0),
             "b": Part("b", "blue", "cube", None, False, 0)}
    ordered, bins = task("", "red -> A then blue -> B"), {"a": "A", "b": "B"}
    assert not check_order(ordered, parts, bins, {"a": 1, "b": 3}, {"a": 9, "b": 4})
    assert check_order(ordered, parts, bins, {"a": 5, "b": 1}, {"a": 6, "b": 2})


@pytest.mark.parametrize(("defect", "summary", "right"), [
    ("chip", "The red cube is damaged.", True), ("none", "The red cube is damaged.", False),
    ("chip", "Something is damaged.", False)])
def test_a_report_must_name_the_damaged_parts(defect, summary, right):
    parts = {"a": Part("a", "red", "cube", "chip", False, 0),
             "b": Part("b", "blue", "cube", None, False, 0)}
    result = JobResult(True, summary, parts=[
        {"color": "red", "shape": "cube", "defect": defect},
        {"color": "blue", "shape": "cube", "defect": "none"}])
    problems = judge(task("", "report damage"), parts, {"a": None, "b": None}, result)
    assert (not problems) == right, problems


def test_faults_are_scored():
    job = run_task(task("put the red parts in bin A", "red -> A"), OfflinePlanner(),
                   {"slip": 1.0})
    assert job["faults"] and {f["fault"] for f in job["faults"]} == {"slip"}
    assert all({"mattered", "noticed", "fixed"} <= set(f) for f in job["faults"])
    assert summarize([job | {"cost_dollars": 0.0}])["faults"]["slip"]["happened"] >= 1


def _fake(number, kind, model, chaos, folder):
    job = {"number": number, "group": 1, "instruction": "", "goal": "red -> A", "right": True,
           "problems": [], "to_move": 1, "moved_right": 1, "summary": "", "refused": False,
           "damage": {"found": 0, "missed": 0, "false_alarms": 0}, "safety": [], "faults": [],
           "steps": 1, "seconds": 60.0, "thinking_seconds": 0.0, "wall_seconds": 1.0,
           "cost_dollars": 0.4,
           "cut_off": False}
    (folder / f"task_{number:03}.json").write_text(json.dumps(job))
    return job


class Here:
    """Runs the work at once, in this process."""

    def __init__(self, *_):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def submit(self, work, *args):
        from concurrent.futures import Future
        future: Future = Future()
        future.set_result(_fake(*args))
        return future


def test_it_stops_at_the_budget_and_goes_on_later(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_benchmark, "ProcessPoolExecutor", Here)
    command = ["--planner", "ai", "--model", "m", "--only", "1", "2", "3", "4",
               "--out", str(tmp_path)]
    main([*command, "--budget", "0.7"])
    assert "budget of $0.70 is spent, 2 tasks left" in capsys.readouterr().out
    main([*command, "--budget", "0.7"])  # what was spent before counts
    assert "2 tasks were done before" in capsys.readouterr().out
    main([*command, "--budget", "5"])
    saved = json.loads((tmp_path / "benchmark_m.json").read_text())
    assert saved["scores"]["right"] == 4 and saved["scores"]["cost_dollars"] == 1.6
    assert saved["scores"]["parts_per_minute"] == 1.0


def test_a_task_that_lost_the_ai_is_not_scored_but_its_cost_counts(tmp_path, monkeypatch, capsys):
    from workcell import ai_planner

    class Gone:
        """Costs something, and then cannot be reached."""

        name, model, thinking_seconds = "ai", "claude-opus-5-6", 0.0

        def __init__(self, model=None):
            self.tokens, self.cut_off = {"output": 10_000}, False

        def run(self, instruction, toolbox):
            self.cut_off = True
            return "the AI could not be reached"

    monkeypatch.setattr(ai_planner, "AIPlanner", Gone)
    monkeypatch.setattr(run_benchmark, "TASKS", [task("", "red -> A")])
    job = run_benchmark._work(1, "ai", "claude-opus-5-6", 0.0, tmp_path)
    assert job["cut_off"] and job["cost_dollars"] == 0.2
    assert not (tmp_path / "task_001.json").exists()
    assert json.loads((tmp_path / "cut_off.jsonl").read_text())["cost_dollars"] == 0.2


def test_it_stops_when_the_ai_cannot_be_reached(tmp_path, monkeypatch, capsys):
    class Lost(Here):
        def submit(self, work, *args):
            future = super().submit(work, *args)
            future.result()["cut_off"] = True
            return future

    monkeypatch.setattr(run_benchmark, "ProcessPoolExecutor", Lost)
    main(["--planner", "ai", "--model", "m", "--only", "1", "2", "3", "--out", str(tmp_path)])
    said = capsys.readouterr().out
    assert "not scored: 1" in said and "the AI cannot be used now, 2 other tasks left" in said
