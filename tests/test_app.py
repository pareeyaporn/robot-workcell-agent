import gc
import time
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture(autouse=True)
def jobs(tmp_path, monkeypatch):
    """Keep the jobs that tests run out of the project's own folder."""
    monkeypatch.setenv("WORKCELL_JOBS", str(tmp_path / "jobs"))
    return tmp_path / "jobs"


@pytest.fixture
def app():
    st.cache_resource.clear()
    page = AppTest.from_file(APP, default_timeout=30).run()
    yield wait_for(page, images)
    st.cache_resource.clear()  # stops the simulation thread


def images(page):
    return [e for e in page.main if e.type in ("imgs", "image", "image_list")]


def wait_for(page, condition, timeout=30):
    """Redraw the page until the simulation has caught up. Slow without a GPU."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        page.run()
        assert not page.exception
        assert not page.error
        if condition(page):
            return page
        time.sleep(0.1)
    raise AssertionError("timed out")


def page_cell():
    """The simulation behind the page."""
    return next(c for c in gc.get_objects()
                if type(c).__name__ == "LiveCell" and not c._stop.is_set())


def answer_key(page):
    return page.dataframe[0].value if page.dataframe else None


def test_page_is_ready_on_the_first_load():
    st.cache_resource.clear()
    page = AppTest.from_file(APP, default_timeout=30).run()
    assert not page.exception
    assert page.selectbox(key="part").value == "part_0" and images(page)


def test_page_shows_the_simulation(app):
    assert not app.info  # no longer starting
    assert len(images(app)) == 3


def test_play_and_pause(app):
    assert app.button(key="play").label == "Pause"
    app.button(key="play").click().run()
    assert app.button(key="play").label == "Play"


def test_answer_key_lists_the_parts(app):
    app.toggle(key="answers").set_value(True).run()
    app.slider(key="n_parts").set_value(5)
    wait_for(app, lambda page: len(answer_key(page)) == 5)


def test_conveyor_can_be_turned_off(app):
    app.toggle(key="answers").set_value(True)
    app.toggle(key="belt").set_value(False)
    wait_for(app, lambda page: set(answer_key(page)["where"]) == {"table"})
    assert app.slider(key="belt_speed").disabled


def test_part_list_follows_the_scene(app):
    app.slider(key="n_parts").set_value(3).run()
    assert len(app.selectbox(key="part").options) == 3


def test_random_scene_changes_the_seed(app):
    before = app.number_input(key="seed").value
    seeds = set()
    for _ in range(3):
        app.button(key="random").click().run()
        seeds.add(app.number_input(key="seed").value)
    assert seeds - {before}


def test_free_camera_and_speed(app):
    app.segmented_control(key="main_view").set_value("Free camera").run()
    app.slider(key="turn").set_value(200)
    app.segmented_control(key="speed").set_value(4.0)
    wait_for(app, lambda page: len(images(page)) == 3)
    cell = page_cell()
    assert cell.view.azimuth == 200 and cell.speed == 4.0


def test_sending_the_arm(app):
    assert app.selectbox(key="part").value == "part_0"
    cell = page_cell()
    cell.speed = 0.5  # slow, to catch it working
    app.segmented_control(key="bin").set_value("reject")
    app.button(key="send").click()
    wait_for(app, lambda page: cell.snapshot().doing == "part_0 → reject")
    app.button(key="send_all").click()
    wait_for(app, lambda page: cell.snapshot().waiting >= 1)
    app.button(key="cancel").click()
    wait_for(app, lambda page: cell.snapshot().waiting == 0)


def score(page, label):
    return next(m.value for m in page.metric if m.label == label)


def test_an_instruction_runs_and_can_be_replayed(app, jobs):
    cell = page_cell()
    app.segmented_control(key="speed").set_value(4.0)
    app.slider(key="n_parts").set_value(2)
    app.toggle(key="belt").set_value(False).run()
    cell.wait_until_ready()
    app.pills(key="example").set_value("good blue parts to B, damaged to reject").run()
    assert app.text_input(key="instruction").value == "good blue parts to B, damaged to reject"
    app.text_input(key="instruction").set_value("put all parts in A").run()
    app.button(key="run").click()
    wait_for(app, lambda page: score(page, "Job") == "Done", timeout=180)
    assert score(app, "Parts sorted") == "2"
    assert [p["where"] for p in cell.snapshot().parts] == ["bin A", "bin A"]

    app.segmented_control(key="page").set_value("Replay").run()
    assert not app.exception and score(app, "Parts sorted") == "0"  # from the first step
    app.slider(key="replay_step").set_value(app.slider(key="replay_step").max).run()
    assert not app.exception
    assert score(app, "Job") == "Done" and score(app, "Parts sorted") == "2"


def test_replay_without_saved_jobs(app):
    app.segmented_control(key="page").set_value("Replay").run()
    assert "No saved jobs" in app.info[0].value


def test_stopping_and_putting_the_held_part_down(app):
    cell = page_cell()
    app.text_input(key="instruction").set_value("put all parts in A").run()
    app.button(key="run").click()
    wait_for(app, lambda page: cell.snapshot().holding, timeout=90)
    app.button(key="stop").click()
    wait_for(app, lambda page: page.warning)
    assert score(app, "Job") == "Stopped"
    app.button(key="put_B").click()
    wait_for(app, lambda page: not cell.snapshot().holding and not cell.snapshot().doing, 90)
    assert sum(p["where"] == "bin B" for p in cell.snapshot().parts) == 1


def test_stop_wins_when_clicked_together_with_run(app):
    app.text_input(key="instruction").set_value("put all parts in A").run()
    app.button(key="run").click()
    app.button(key="stop").click().run()
    shot = page_cell().snapshot()
    assert shot.doing is None and shot.waiting == 0 and not shot.events


def test_typing_stop_stops_the_arm(app):
    cell = page_cell()
    app.text_input(key="instruction").set_value("put all parts in A").run()
    app.button(key="run").click()
    wait_for(app, lambda page: cell.snapshot().doing)
    app.text_input(key="instruction").set_value("Stop!").run()
    app.button(key="run").click()
    wait_for(app, lambda page: score(page, "Job") == "Stopped")
    assert cell.snapshot().waiting == 0
