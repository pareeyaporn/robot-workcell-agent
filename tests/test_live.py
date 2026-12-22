import time

import pytest

from workcell.live import LiveCell, SceneSettings


@pytest.fixture
def live():
    cell = LiveCell(SceneSettings(seed=3, n_parts=4))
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


def test_plays_and_shows_every_camera(live):
    shot = wait_for(live, lambda s: s.time > 0.3)
    assert set(shot.frames) == {"front", "overhead", "wrist", "free"}
    assert all(image.startswith(b"\xff\xd8") for image in shot.frames.values())  # JPEG
    assert len(shot.parts) == 4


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
