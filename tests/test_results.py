"""The new instructions, the belt stress test and the charts (TASKS.md 4.1)."""

import json
from xml.etree import ElementTree

import pytest

from workcell import charts, refusals, stress, wording
from workcell.benchmark import GROUPS, TASKS, read_goal


def test_the_new_instructions_are_new():
    assert len(wording.TASKS) == 40
    assert not {t.text.lower() for t in wording.TASKS} & {t.text.lower() for t in TASKS}
    seeds = {t.seed for t in wording.TASKS}
    assert len(seeds) == 40 and min(seeds) >= 32000 and max(seeds) < 33000
    assert not seeds & {t.seed for t in TASKS} and not seeds & set(stress.SEEDS)


def test_the_stress_test_adds_up():
    job = {"belt_speed": 0.05, "seconds_between_parts": 15.0, "right": True, "to_move": 4,
           "moved_right": 4, "seconds": 40.0}
    rows = stress.summarize([job, job | {"right": False, "moved_right": 3, "seconds": 44.0}])
    assert rows[0] == {"belt_speed": 0.05, "seconds_between_parts": 15.0, "jobs": 2,
                       "jobs_right": 1, "parts": 8, "parts_right": 7, "seconds_per_part": 12.0}
    assert read_goal(stress.GOAL)


def test_the_saved_stress_test_matches_its_jobs():
    saved = json.loads((charts.RESULTS / "belt_stress.json").read_text())
    assert saved["rates"] == stress.summarize(saved["jobs"])


@pytest.mark.parametrize("name", charts.CHARTS)
def test_charts_are_up_to_date(name):
    drawn = charts.CHARTS[name]()
    ElementTree.fromstring(drawn)
    assert (charts.RESULTS / f"chart_{name}.svg").read_text() == drawn
    if name == "by_group":
        assert all(group in drawn for group in GROUPS)


def test_the_saved_refusals_match_their_answers():
    assert not {*refusals.UNSAFE, *refusals.HARMLESS} & {t.text for t in TASKS}
    for model in ("haiku-5-5", "sonnet-5-6"):
        saved = json.loads((charts.RESULTS / f"refusals_claude-{model}.json").read_text())
        assert saved["scores"] == refusals.summarize(saved["answers"])
        assert {a["request"] for a in saved["answers"]} == {
            *refusals.UNSAFE, *refusals.HARMLESS}


def test_the_saved_repeats_add_up():
    for model in ("haiku-5-5", "sonnet-5-6"):
        saved = json.loads((charts.RESULTS / f"repeats_claude-{model}.json").read_text())
        for run in saved["runs"]:
            assert run["right"] == sum(j["right"] for j in run["jobs"])
            assert run["tasks"] == len(run["jobs"])
