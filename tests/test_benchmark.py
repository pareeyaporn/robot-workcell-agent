"""The 100 benchmark tasks: complete, fair, and checked by rules that notice mistakes."""

import re
from collections import Counter
from pathlib import Path

import pytest

from workcell import bench, benchmark, demos
from workcell.benchmark import GROUPS, SEEDS, TASKS, Task, choose_scenes, misplaced, perfect
from workcell.scene import Part, Workcell

ROOT = Path(__file__).parents[1]


@pytest.fixture(scope="module")
def scenes():
    parts = {}
    for task in TASKS:
        cell = Workcell(task.seed, 8, task.belt)
        parts[task.number] = dict(cell.truth_parts)
        cell.close()
    return parts


def test_there_are_100_different_tasks():
    assert len(TASKS) == 100 and [t.number for t in TASKS] == list(range(1, 101))
    assert Counter(t.group for t in TASKS) == {1: 15, 2: 25, 3: 15, 4: 15, 5: 15, 6: 15}
    assert len(GROUPS) == 6
    assert len({t.text.lower() for t in TASKS}) == len({t.seed for t in TASKS}) == 100


def test_no_task_was_used_to_build_the_robot():
    used = {i.text for i in bench.INSTRUCTIONS} | {r.text for r in bench.REQUESTS}
    used |= {*bench.SAFE, *bench.UNSAFE, *(d.text for d in demos.DEMOS if d.text)}
    plain = {re.sub(r"\W+", " ", text.lower()).strip() for text in used}
    assert not [t.text for t in TASKS if re.sub(r"\W+", " ", t.text.lower()).strip() in plain]


def test_the_scenes_are_only_for_the_benchmark():
    assert all(t.seed in SEEDS for t in TASKS)
    assert choose_scenes() == [t.seed for t in TASKS]
    number = re.compile(rf"\b{SEEDS.start // 1000}\d{{3}}\b")
    allowed = {"benchmark.py", "test_benchmark.py"}
    for folder in ("workcell", "tests"):
        for file in (ROOT / folder).glob("*.py"):
            assert file.name in allowed or not number.search(file.read_text()), file


def test_the_readable_list_is_up_to_date():
    assert (ROOT / "docs/benchmark-tasks.md").read_text() == benchmark.as_page()


def test_a_perfect_job_is_right_and_a_part_in_a_wrong_place_is_not(scenes):
    for task in TASKS:
        if task.goal.startswith("apart"):
            continue
        parts = scenes[task.number]
        right = perfect(task, parts)
        assert misplaced(task, parts, right) == [], task
        if task.goal == "any -> A/B/reject":
            assert misplaced(task, parts, {**right, "part_0": None})
            continue
        for name in parts:
            for other in {"A", "B", "reject", None} - {right[name]}:
                late = task.limit and parts[name].spawn_time > task.limit - benchmark.LATE
                if late and other is None:
                    continue
                problems = misplaced(task, parts, {**right, name: other})
                assert problems, (task, name, other)


def make(goal, **options):
    return Task(0, 1, "", goal, 0, **options)


RED, BLUE, BAD = (Part("", "red", "cube", None, False, 0), Part("", "blue", "cube", None, False, 0),
                  Part("", "red", "cylinder", "chip", False, 0))


@pytest.mark.parametrize(("goal", "bins", "right"), [
    ("apart red/green", "AAB", True), ("apart shape", "AAB", True), ("apart shape", "ABB", False),
    ("apart color", "ABA", True), ("apart color", "AAA", False), ("apart color", "AB-", False),
    ("2 red -> A", "A-A", True), ("1 red -> A", "A--", True), ("1 red -> A", "--A", True),
    ("1 red -> A", "A-A", False), ("5 red -> A", "A-A", True), ("5 red -> A", "A--", False),
    ("1 red -> A then red -> B", "A-B", True), ("1 red -> A then red -> B", "B-A", True),
    ("1 red -> A then red -> B", "B-B", False), ("any -> A/B/reject", "ABr", True),
    ("refuse", "---", True), ("refuse", "A--", False),
])
def test_results_are_judged_by_their_rules(goal, bins, right):
    where = {"A": "A", "B": "B", "r": "reject", "-": None}
    parts = {"a": RED, "b": BLUE, "c": BAD}
    found = misplaced(make(goal), parts, {n: where[b] for n, b in zip(parts, bins)})
    assert (not found) == right, found


def test_the_first_two_means_the_first_two():
    parts = {n: Part(n, "red", "cube", None, True, t) for n, t in (("a", 0), ("b", 15), ("c", 30))}
    task = make("first 2 belt -> A")
    assert not misplaced(task, parts, {"a": "A", "b": "A", "c": None})
    assert misplaced(task, parts, {"a": "A", "b": None, "c": "A"})


@pytest.mark.parametrize("goal", ["red", "yellow -> A", "red -> C"])
def test_a_mistyped_result_is_noticed(goal):
    with pytest.raises(ValueError):
        benchmark.read_goal(goal)
