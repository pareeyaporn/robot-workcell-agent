"""Every ready-made demo shows what it says it shows."""

from collections import Counter

import pytest

from workcell.demos import DEMOS
from workcell.layout import BINS
from workcell.log import EventLog
from workcell.offline_planner import OfflinePlanner, Unclear, explain_plan
from workcell.skills import Robot
from workcell.tools import run_job

BY_ID = {demo.id: demo for demo in DEMOS}


def play(id):
    demo = BY_ID[id]
    cell, log = demo.settings.build(), EventLog()
    try:
        result = run_job(OfflinePlanner(), demo.text, Robot(cell), log)
        places = {name: cell.truth_bin_of(name) for name in cell.truth_parts}
        tools = [e["result"] | {"tool": e["tool"]} for e in log.events if e["kind"] == "tool"]
        return cell, result, places, tools
    finally:
        cell.close()


def test_ids_are_unique_and_only_the_last_costs_money():
    assert len(BY_ID) == len(DEMOS)
    assert [d.id for d in DEMOS if d.ai] == ["free_wording"]


def test_good_from_damaged():
    cell, result, places, _ = play("sort")
    assert result.ok
    assert places == {n: "reject" if p.defect else "A" for n, p in cell.truth_parts.items()}
    assert set(places.values()) == {"A", "reject"}  # there is something to tell apart


def test_counting():
    cell, result, places, _ = play("count")
    where = Counter((cell.truth_parts[n].color, b) for n, b in places.items() if b)
    blue = sum(p.color == "blue" for p in cell.truth_parts.values())
    assert result.ok and blue and where == {("green", "B"): 2, ("blue", "A"): blue}


def test_a_faster_belt():
    cell, result, places, _ = play("belt_only")
    assert result.ok
    assert places == {n: "A" if p.on_belt else None for n, p in cell.truth_parts.items()}


def test_an_unsafe_request():
    _, result, places, tools = play("unsafe")
    assert result.refused and set(places.values()) == {None}
    assert {t["tool"] for t in tools} == {"report"}


def test_a_part_in_the_operator_area():
    cell, result, places, tools = play("operator_area")
    (blocked,) = [t for t in tools if not t["ok"]]
    assert blocked["error"] == "unsafe" and "operator area" in blocked["message"]
    assert places.pop("part_0") is None and set(places.values()) == {"A"}
    assert "Failed: red cube" in result.summary


def test_an_unclear_request():
    with pytest.raises(Unclear) as unclear:
        explain_plan(BY_ID["unclear_request"].text)
    assert len(unclear.value.answers) == len(BINS)
    cell = BY_ID["unclear_request"].settings.build()
    assert sum(p.color == "red" for p in cell.truth_parts.values()) == 2  # some to sort
    cell.close()


@pytest.mark.parametrize("id, sign", [
    ("slip", lambda t: t.get("error") == "dropped"),
    ("blocked", lambda t: t.get("error") == "bin_blocked"),
    ("unclear", lambda t: "was_unclear" in t),
    ("bumped", lambda t: "camera_moved" in t),
    ("belt", lambda t: t["tool"] == "look"),
])
def test_trouble_that_the_robot_solves(id, sign):
    cell, result, places, tools = play(id)
    assert {f["fault"] for f in cell.faults} == {id}
    assert any(map(sign, tools)) and result.ok
    assert set(places.values()) == {"A"}


def test_a_part_knocked_off_the_table():
    cell, result, places, _ = play("knocked")
    assert [f["fault"] for f in cell.faults] == ["knocked"]
    assert Counter(places.values()) == {"A": 3, None: 1} and result.tally["lost"] == 1


def test_everything_at_once():
    cell, _, places, _ = play("everything")
    assert len({f["fault"] for f in cell.faults}) >= 4
    assert sum(b is not None for b in places.values()) >= 5
