import threading
import time

import pytest

from workcell import ai, ai_planner
from workcell.live import LiveCell, SceneSettings
from workcell.mission import follow, read_log
from workcell.recording import Recording


@pytest.fixture
def live():
    cell = LiveCell(SceneSettings(seed=3, n_parts=4), height=180)
    yield cell
    cell.stop()


def wait_for(live, condition, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        shot = live.snapshot()
        if condition(shot):
            return shot
        time.sleep(0.02)
    raise AssertionError("timed out")


def test_plays_and_shows_the_chosen_views(live):
    shot = wait_for(live, lambda s: s.time > 0.3)
    assert set(shot.frames) == {"front", "overhead", "wrist"}
    assert all(frame.jpeg.startswith(b"\xff\xd8") for frame in shot.frames.values())  # JPEG
    assert len(shot.parts) == 4
    live.choice = live.choice.showing("belt", ["bins"])
    shot = wait_for(live, lambda s: s.main == "belt")
    assert set(shot.frames) == {"belt", "bins"}


def test_pause_stops_time_and_play_resumes_it(live):
    wait_for(live, lambda s: s.time > 0)
    live.playing = False
    paused = wait_for(live, lambda s: not s.playing)
    later = wait_for(live, lambda s: s is not paused)
    assert later.time == paused.time
    live.playing = True
    wait_for(live, lambda s: s.time > paused.time)


def test_reset_starts_the_requested_scene(live):
    wait_for(live, lambda s: s.time > 0.3)
    live.playing = False
    wanted = SceneSettings(seed=9, n_parts=2, belt=False)
    live.reset(wanted)
    shot = wait_for(live, lambda s: s.settings == wanted)
    assert shot.time == 0
    assert [p["where"] for p in shot.parts] == ["table", "table"]


def test_impossible_scene_keeps_the_current_one(live):
    before = wait_for(live, lambda s: s.frames)
    live.reset(SceneSettings(n_parts=60, belt=False))
    shot = wait_for(live, lambda s: s.error)
    assert "do not fit" in shot.error
    assert shot.settings == before.settings and shot.frames
    live.reset(SceneSettings(seed=1))
    wait_for(live, lambda s: s.error is None and s.settings.seed == 1)


def test_arm_delivers_on_request(live):
    live.speed = 8.0
    wait_for(live, lambda s: s.frames)
    live.deliver("part_0", "B")
    live.home()
    wait_for(live, lambda s: s.doing == "part_0 → B")
    shot = wait_for(live, lambda s: len(s.log) == 2, timeout=90)
    assert shot.log == ("arm: home", "part_0: picked from the table, placed in B")
    assert next(p for p in shot.parts if p["part"] == "part_0")["where"] == "bin B"


def test_new_scene_interrupts_the_arm(live):
    wait_for(live, lambda s: s.frames)
    live.deliver("part_0", "A")
    live.deliver("part_1", "A")
    wait_for(live, lambda s: s.doing)
    wanted = SceneSettings(seed=9, n_parts=2)
    live.reset(wanted)
    shot = wait_for(live, lambda s: s.settings == wanted)
    assert shot.doing is None and shot.waiting == 0 and shot.log == ()


def test_pause_holds_the_arm(live):
    wait_for(live, lambda s: s.frames)
    live.deliver("part_0", "A")
    wait_for(live, lambda s: s.doing)
    live.playing = False
    paused = wait_for(live, lambda s: not s.playing)
    later = wait_for(live, lambda s: s is not paused)
    assert later.time == paused.time and later.doing


def test_an_instruction_is_carried_out_and_saved(tmp_path):
    live = LiveCell(SceneSettings(seed=3, n_parts=2, belt=False), save_to=tmp_path, height=180)
    try:
        live.speed = 8.0
        live.instruct("put all parts in B")
        shot = wait_for(live, lambda s: follow(s.events).state == "done", timeout=180)
        assert [p["where"] for p in shot.parts] == ["bin B", "bin B"]
        (log,) = tmp_path.glob("*/job.jsonl")
        assert follow(read_log(log)) == follow(shot.events)
        assert shot.job == log.parent.name
        recording = Recording(log.parent)
        assert recording.settings == shot.settings
        assert recording.times[-1] - recording.times[0] == pytest.approx(
            follow(shot.events).seconds, abs=0.3)
    finally:
        live.stop()


def test_stop_halts_the_arm_and_clears_the_line(live):
    wait_for(live, lambda s: s.frames)
    live.instruct("put all parts in A")
    live.home()
    wait_for(live, lambda s: s.step and s.step["tool"] == "pick")
    live.stop_job()
    asked = time.monotonic()
    shot = wait_for(live, lambda s: s.doing is None)
    assert time.monotonic() - asked < 2
    assert shot.waiting == 0 and follow(shot.events).state == "stopped"
    live.home()  # it can go on afterwards
    wait_for(live, lambda s: s.log[0] == "arm: home", timeout=180)


def test_stop_works_while_paused(live):
    wait_for(live, lambda s: s.frames)
    live.instruct("put all parts in A")
    wait_for(live, lambda s: s.doing)
    live.playing = False
    wait_for(live, lambda s: not s.playing)
    live.stop_job()
    wait_for(live, lambda s: s.doing is None)


def test_stop_does_not_wait_for_the_ai(live, monkeypatch):
    answer = threading.Event()
    asked = threading.Event()

    def slow(*args, **kwargs):
        asked.set()
        answer.wait(30)
        raise ai.AIError("too late")

    monkeypatch.setattr(ai, "make_client", lambda: object())
    monkeypatch.setattr(ai_planner.ai, "ask", slow)
    wait_for(live, lambda s: s.frames)
    live.instruct("clean up", ai=True)
    assert asked.wait(10)
    live.stop_job()
    shot = wait_for(live, lambda s: s.doing is None and s.events, timeout=5)
    answer.set()
    assert follow(shot.events).state == "stopped"


def test_a_new_job_waits_for_the_held_part(live):
    live.speed = 8.0
    wait_for(live, lambda s: s.frames)
    live.instruct("put all parts in A")
    wait_for(live, lambda s: s.holding, timeout=90)
    live.stop_job()
    wait_for(live, lambda s: s.doing is None)
    live.instruct("put all parts in B")
    shot = wait_for(live, lambda s: "still holds" in s.log[0])
    assert shot.holding
    live.put_down("reject")
    shot = wait_for(live, lambda s: not s.holding and s.doing is None, timeout=180)
    assert "in the cup" not in {p["now"] for p in follow(shot.events).parts.values()}


def test_shows_what_the_robot_is_after(live):
    wait_for(live, lambda s: s.frames)
    live.instruct("put all parts in A")
    shot = wait_for(live, lambda s: s.step and s.step["tool"] == "pick" and s.drawing
                    and "path" in s.drawing)
    assert shot.drawing["label"].startswith("Picking up p") and "box" in shot.drawing
    live.speed = 4.0
    shot = wait_for(live, lambda s: s.step and s.step["tool"] == "place" and s.drawing, 90)
    assert shot.drawing["label"] == "Placing in A" and len(shot.drawing["bin"]) == 4


def test_stopping_as_the_cup_grabs_a_part_remembers_which(live):
    wait_for(live, lambda s: s.frames)
    live.instruct("put all parts in A")
    wait_for(live, lambda s: s.holding and s.step["tool"] == "pick", timeout=180)
    live.stop_job()
    board = follow(wait_for(live, lambda s: s.doing is None).events)
    assert board.held and board.parts[board.held]["now"] == "in the cup"
