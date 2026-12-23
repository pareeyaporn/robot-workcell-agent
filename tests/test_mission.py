"""What the dashboard says about a job, worked out from its event log."""

import json

from workcell.mission import doing, follow, last_seen, read_log


def tool(step, time, name, args=None, result=None, **more):
    return {"step": step, "time": time, "kind": "tool", "tool": name, "args": args or {},
            "result": {"ok": True, **(result or {})}, "seconds": 1.0, **more}


def seen(name, x=0.4):
    return {"id": name, "color": "red", "shape": "cube", "x": x, "y": 0.0, "on_belt": False,
            "speed": 0.0, "visible": True}


START = {"step": 1, "time": 10.0, "kind": "instruction", "instruction": "red to A",
         "planner": "offline", "seed": 1}
RED = {"color": "red", "shape": "cube"}
JOB = [
    START,
    tool(2, 10.0, "look", result={"parts": [seen("p1"), seen("p2")]}),
    tool(3, 11.0, "inspect", {"part_id": "p1"},
         {**RED, "defect": True, "type": "chip", "confidence": 0.9}, image="job/step_003.png"),
    tool(4, 12.0, "pick", {"part_id": "p1"}, {"ok": False, "error": "unsafe"}),
    tool(5, 13.0, "pick", {"part_id": "p1"}, RED),
    tool(6, 14.0, "place", {"bin": "A"}),
    tool(7, 15.0, "pick", {"part_id": "p2"}, RED),
]


def test_counts_what_happened():
    board = follow(JOB)
    assert (board.placed, board.damaged, board.recovered, board.blocked) == (1, 1, 1, 1)
    assert [s.mark for s in board.steps] == ["ok", "ok", "blocked", "recovered", "ok", "ok"]
    assert board.parts["p1"] == {"part": "p1", **RED, "damage": "chip", "now": "bin A"}
    assert board.parts["p2"]["now"] == "in the cup"
    assert board.seconds == 6.0 and board.per_minute == 10.0  # from the start of the job
    assert board.steps[1].image == "job/step_003.png"
    assert board.state == "running"


def test_how_a_job_ended():
    def ended(ok, problem=None):
        return {"step": 9, "time": 20.0, "kind": "end", "ok": ok, "summary": "s",
                "problem": problem, "tokens": {}}

    refusal = tool(2, 10.0, "report", {"summary": "No.", "refused": True})
    assert follow([START, ended(True)]).state == "done"
    assert follow([START, ended(False, "the AI stopped")]).state == "unfinished"
    assert follow([START, ended(False, "stopped")]).state == "stopped"
    assert follow([START, refusal, ended(True)]).state == "refused"
    assert follow([]).per_minute is None


def test_picked_parts_are_no_longer_on_the_table():
    time, parts = last_seen(JOB)
    assert time == 11.0 and parts == []
    assert [p["id"] for p in last_seen(JOB[:5])[1]] == ["p2"]


def test_reads_a_log_that_was_cut_off(tmp_path):
    path = tmp_path / "job.jsonl"
    path.write_text(json.dumps(START) + "\n" + '{"step": 2, "ti')
    assert read_log(path) == [START]


def test_says_what_happened_and_why():
    looked, checked, blocked, *_, placed, _ = follow(JOB).steps
    assert looked.text == "Looked over the cell"
    assert (checked.text, checked.detail) == ("Chip found on p1, red cube", "Damaged, 90% sure")
    assert checked.damaged and "safety shield" in blocked.detail
    assert placed.text == "Placed in A"
    said = tool(8, 16.0, "place", {"bin": "reject"}, why="It is damaged, so it goes to Reject.")
    assert follow([*JOB, said]).steps[-1].why == "It is damaged, so it goes to Reject."
    assert follow(JOB).held == "p2" and follow([*JOB, said]).held is None
    assert doing(follow(JOB), "pick", {"part_id": "p1"}) == "Picking up p1, red cube"
    assert doing(follow(JOB), "place", {"bin": "reject"}) == "Placing in Reject"


def test_the_same_failure_again_is_one_line():
    late = {"ok": False, "error": "too_late"}
    steps = follow([*JOB[:2], *(tool(n, 10.0 + n, "inspect", {"part_id": "p2"}, late)
                                for n in (3, 4, 5))]).steps
    assert [(s.time, s.tries) for s in steps] == [(10.0, 1), (13.0, 3)]
