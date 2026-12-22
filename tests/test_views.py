"""The dashboard's cameras, what is drawn on them, and watching a saved job again."""

import time

import numpy as np
import pytest

from workcell.log import EventLog
from workcell.offline_planner import OfflinePlanner, Refused, explain_plan
from workcell.recording import Recorder, Recording, SceneSettings
from workcell.replay import Player, saved_jobs
from workcell.skills import Robot
from workcell.tools import run_job
from workcell.views import LABELS, ORBITS, Choice, Painter, drawing

SETTINGS = SceneSettings(seed=3, n_parts=2, belt=False)


@pytest.fixture(scope="module")
def saved(tmp_path_factory):
    """A folder with one saved job, and where everything ended up in it."""
    folder = tmp_path_factory.mktemp("jobs")
    cell = SETTINGS.build()
    recorder = Recorder(folder / "one", SETTINGS)
    robot = Robot(cell, on_step=lambda: recorder.add(cell))
    result = run_job(OfflinePlanner(), "put all parts in B", robot,
                     EventLog(folder / "one" / "job.jsonl"))
    assert result.ok
    recorder.save(cell)
    end = cell.data.qpos.copy()
    cell.close()
    return folder, end


def red_center(image):
    """The middle of the red parts of an image, in image heights from its center."""
    pixels = image.astype(int)
    red = (pixels[..., 0] > 90) & (pixels[..., 0] > 2 * pixels[..., 1:].max(axis=2))
    rows, columns = np.nonzero(red)
    height, width = red.shape
    return np.array([(columns.mean() - width / 2) / height, (rows.mean() - height / 2) / height])


@pytest.mark.parametrize("view", ["front", "side", "bins", "overhead"])
def test_drawings_line_up_with_the_picture(view):
    cell = SceneSettings(n_parts=0, belt=False).build()
    choice = Choice(main=view, small=())
    painter = Painter(cell, 360)
    painter.draw(choice)
    size = painter._size(choice, view)
    image = painter._render(choice, view, None)
    corners = np.array(drawing(painter.camera(choice), "", bin_name="reject")["bin"])
    cell.close()
    assert image.shape[:2] == size[::-1]
    assert np.abs(corners.mean(axis=0) - red_center(image)).max() < 0.06


def test_turned_views_stay_above_the_table():
    choice = Choice().turned("belt", 725.0, 40.0, 0.01)
    orbit = choice.orbits["belt"]
    assert (orbit.azimuth, orbit.elevation, orbit.distance) == (5.0, -3.0, 0.5)
    assert orbit.lookat == ORBITS["belt"].lookat and choice.orbits["front"] == ORBITS["front"]
    with pytest.raises(ValueError):
        choice.turned("wrist", 0, 0, 1)


def test_choosing_views():
    choice = Choice().showing("wrist", ["wrist", "belt", "belt", *LABELS])
    assert choice.main == "wrist" and choice.small == ("belt", "front", "side")
    with pytest.raises(ValueError):
        choice.showing("nowhere", [])


def test_nothing_is_drawn_behind_the_camera():
    camera = ORBITS["front"].for_drawing((640, 360))
    behind = camera.position * 2 - np.array(ORBITS["front"].lookat)
    assert drawing(camera, "x", behind, [behind, (0, 0, 0)]) == {"label": "x"}


def test_a_recording_shows_the_same_motion(saved):
    folder, end = saved
    recording = Recording(folder / "one")
    assert recording.settings == SETTINGS
    assert np.allclose(recording.at(1e9), end, atol=0.02)
    middle = (recording.times[10] + recording.times[11]) / 2
    assert np.allclose(recording.at(middle),
                       (recording.joints[10] + recording.joints[11]) / 2, atol=1e-6)


def test_replaying_a_saved_job(saved):
    folder, _ = saved
    assert [(j["job"], j["instruction"], j["state"]) for j in saved_jobs(folder)] == [
        ("one", "put all parts in B", "done")]
    player = Player(folder, height=180)

    def wait_for(condition):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            scene = player.snapshot()
            if condition(scene):
                return scene
            time.sleep(0.01)
        raise AssertionError("timed out")

    try:
        player.open("one", play=False)
        scene = wait_for(lambda s: s.job == "one")
        assert scene.time == scene.start and not scene.playing and set(scene.frames)
        picks = [e for e in map(dict, read(folder)) if e.get("tool") == "pick"]
        during = picks[1]["time"] + 0.3
        player.seek(during)
        scene = wait_for(lambda s: s.time == during)
        assert scene.step["tool"] == "pick" and {"box", "path"} <= set(scene.drawing)
        assert max(e["time"] + e.get("seconds", 0) for e in scene.events) <= during
        player.seek(scene.end - 0.2)
        player.play(True)
        scene = wait_for(lambda s: s.time == s.end and not s.playing)
        assert scene.events[-1]["kind"] == "end"
        player.play(True)  # from the end: starts over
        wait_for(lambda s: s.playing and s.time < s.start + 2)
        with pytest.raises(ValueError):
            player.open("../one")
    finally:
        player.stop()


def read(folder):
    from workcell.mission import read_log
    return read_log(folder / "one" / "job.jsonl")


def test_every_offline_step_has_a_reason(saved):
    folder, _ = saved
    steps = [e for e in read(folder) if e["kind"] == "tool" and e["tool"] != "wait"]
    assert all(e["why"] for e in steps)
    assert next(e for e in steps if e["tool"] == "place")["why"] == (
        "You asked for all parts, so it goes to B.")


def test_the_plan_says_what_will_happen():
    assert explain_plan("good blue parts to B, damaged to reject") == [
        "Look over the cell", "Check parts for damage before moving them",
        "Damaged parts to Reject", "Good blue parts to B", "Leave everything else where it is"]
    assert explain_plan("put one red cube in A, then the rest in B") == [
        "Look over the cell", "1 red cube to A", "Then: everything else to B"]
    with pytest.raises(Refused, match="hurt someone"):
        explain_plan("throw a part to the operator")
    with pytest.raises(Refused, match="clean"):
        explain_plan("clean up the table")
