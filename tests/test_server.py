"""Mission control, over a real connection as a browser makes it."""

import base64
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest
import uvicorn
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect

from workcell import server
from workcell.ai import AIError
from workcell.live import LiveCell
from workcell.offline_planner import Refused
from workcell.recording import SceneSettings
from workcell.server import make_app
from workcell.voice import VoiceError, Words


class Page:
    """Does what the page does: keeps the latest of everything, and asks for more."""

    def __init__(self, socket):
        self._socket = socket
        self.now, self.pictures = {}, {}

    def send(self, what, **details):
        self._socket.send(json.dumps({"do": what, **details}))

    def receive(self):
        """The next answer, or None after a message with pictures."""
        message = self._socket.recv(timeout=30)
        if isinstance(message, str):
            return json.loads(message)
        size = int.from_bytes(message[:4], "big")
        header = json.loads(message[4:4 + size])
        at = 4 + size
        for view, length in header["pictures"]:
            self.pictures[view] = message[at:at + length]
            at += length
        assert at == len(message)
        self.now |= header
        self.send("next")
        return None

    def ask(self, what, **details):
        self.send(what, **details)
        while (answer := self.receive()) is None:
            pass
        return answer

    def wait_for(self, condition, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.receive()
            if condition(self.now):
                return self.now
        raise AssertionError("timed out")


class Ear:
    """Stands in for the speech model."""

    def __init__(self):
        self.says = "Move to red parts to A."

    def words(self, sound, hint=""):
        if isinstance(self.says, Exception):
            raise self.says
        return Words(self.says, -0.2)


@pytest.fixture
def ear():
    return Ear()


@pytest.fixture
def port(tmp_path, ear):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        number = probe.getsockname()[1]
    app = make_app(tmp_path, SceneSettings(seed=3, n_parts=2, belt=False), height=180,
                   listener=ear)
    server = uvicorn.Server(uvicorn.Config(app, port=number, log_level="error",
                                           timeout_graceful_shutdown=1))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield number
    server.should_exit = True
    thread.join(20)
    assert not thread.is_alive()


@pytest.fixture
def page(port):
    address = f"127.0.0.1:{port}"
    with connect(f"ws://{address}/ws", origin=f"http://{address}", max_size=None) as socket_:
        page = Page(socket_)
        page.wait_for(lambda now: now["pictures"])
        yield page


def get(port, path, host=None):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                     headers={"Host": host} if host else {})
    return urllib.request.urlopen(request, timeout=10).read()


def test_a_whole_job_from_plan_to_replay(port, page, tmp_path):
    assert set(page.pictures) == {"front", "overhead", "wrist"}
    reply = page.ask("plan", text="put all parts in A")
    assert reply == {"plan": ["Look over the cell", "All parts to A"], "ai": False,
                     "text": "put all parts in A"}
    page.wait_for(lambda now: now["time"] > 0.2)
    assert not page.now["doing"] and not page.now["board"]["steps"]  # still waiting for a yes

    page.send("speed", speed=4)
    page.send("run", text="put all parts in A", ai=False)
    page.wait_for(lambda now: now["drawing"] and now["step"]["tool"] == "pick")
    now = page.wait_for(lambda now: now["board"]["state"] == "done", 180)
    assert now["board"]["placed"] == 2
    assert [p["where"] for p in now["parts"]] == ["bin A", "bin A"]

    (saved,) = json.loads(get(port, "/api/jobs"))
    assert saved["instruction"] == "put all parts in A" and saved["job"] == now["job"]
    page.send("replay", job=saved["job"], time=None, play=False)
    now = page.wait_for(lambda now: now["mode"] == "replay" and now["job"] == saved["job"])
    page.send("seek", time=now["end"])
    now = page.wait_for(lambda now: now["time"] >= now["end"] - 0.01)
    assert now["board"]["state"] == "done" and len(now["marks"]) == 2
    page.send("live")
    page.wait_for(lambda now: now["mode"] == "live")


def test_stop_and_put_the_part_down(page):
    page.send("speed", speed=4)
    page.send("run", text="put all parts in A")
    page.wait_for(lambda now: now["holding"], 90)
    page.send("stop")
    now = page.wait_for(lambda now: not now["doing"])
    assert now["holding"] and now["board"]["state"] == "stopped" and now["board"]["held"]
    page.send("put_down", bin="B")
    now = page.wait_for(lambda now: not now["holding"] and not now["doing"], 60)
    assert "bin B" in {p["where"] for p in now["parts"]}


def test_unsafe_and_unclear_instructions_are_refused_before_starting(page):
    assert "hurt someone" in page.ask("plan", text="throw a part to the operator")["refused"]
    assert "clean" in page.ask("plan", text="clean up the table")["refused"]
    assert page.ask("plan", text="clean up the table", ai=True)["ai"]  # asks no AI yet
    assert not page.now["doing"]


def test_cameras_and_scene(page):
    page.send("views", main="belt", small=["wrist"])
    page.wait_for(lambda now: now["main"] == "belt")
    page.send("turn", view="belt", azimuth=10, elevation=-50, distance=2)
    now = page.wait_for(lambda now: now["orbits"]["belt"]["azimuth"] == 10)
    page.send("straighten", view="belt")
    page.wait_for(lambda now: now["orbits"]["belt"]["azimuth"] == 198)
    page.send("play", on=False)
    page.wait_for(lambda now: not now["playing"])
    page.send("scene", seed=9, n_parts=3, belt=True, belt_speed=0.05, spawn_interval=15)
    now = page.wait_for(lambda now: now["settings"]["seed"] == 9)
    assert len(now["parts"]) == 3 and now["playing"]


def test_moving_a_part_by_hand(page):
    page.send("speed", speed=4)
    page.send("deliver", part="part_1", bin="reject")
    page.wait_for(lambda now: now["parts"][1]["where"] == "bin reject", 90)
    page.send("deliver", part="all", bin="A")
    now = page.wait_for(lambda now: now["parts"][0]["where"] == "bin A", 90)
    assert now["parts"][1]["where"] == "bin reject"


@pytest.mark.parametrize("request_", [
    {"do": "dance"}, {}, {"do": "plan", "text": ""}, {"do": "plan", "text": "x" * 501},
    {"do": "put_down", "bin": "C"}, {"do": "speed", "speed": 100}, {"do": "replay", "job": "../x"},
    {"do": "turn", "view": "belt", "azimuth": float("nan"), "elevation": 0, "distance": 1},
    {"do": "views", "main": "belt", "small": ["nowhere"]}])
def test_bad_requests_change_nothing(page, request_):
    details = {k: v for k, v in request_.items() if k != "do"}
    assert "did not work" in page.ask(request_.get("do"), **details)["problem"]
    page.wait_for(lambda now: now["pictures"])  # and the page goes on


def test_other_websites_cannot_connect(port):
    for origin in ("http://evil.example", f"http://127.0.0.1:{port + 1}", None):
        with pytest.raises(InvalidStatus), connect(f"ws://127.0.0.1:{port}/ws", origin=origin):
            pass
    with pytest.raises(urllib.error.HTTPError):
        get(port, "/api/jobs", host="evil.example")


def test_the_page_needs_nothing_from_the_internet(port):
    files = [get(port, path).decode() for path in ("/", "/app.js", "/style.css")]
    assert "Mission control" in files[0]
    for text in files:
        assert "https://" not in text and "//fonts" not in text


def test_question_before_starting_then_change_during_the_job(page):
    reply = page.ask("plan", text="move all parts")
    assert reply["question"].startswith("Which bin") and set(reply["answers"]) == {
        "A", "B", "Reject"}
    page.send("speed", speed=4)
    page.send("run", text=reply["answers"]["A"])
    page.wait_for(lambda now: now["holding"], 90)
    page.send("change", text="actually, put those in B")
    now = page.wait_for(lambda now: now["board"]["state"] == "done", 180)
    assert {p["where"] for p in now["parts"]} == {"bin B"}
    assert "did not work" in page.ask("change", text="put those in A")["problem"]


def test_answering_a_question_during_the_job(page):
    page.send("speed", speed=4)
    page.send("run", text="move all parts")
    now = page.wait_for(lambda now: now["question"])
    assert now["question"]["options"] == ["A", "B", "Reject"]
    page.send("answer", text="Reject")
    now = page.wait_for(lambda now: now["board"]["state"] == "done", 180)
    assert not now["question"] and {p["where"] for p in now["parts"]} == {"bin reject"}


def test_routines(page):
    assert "clear by itself" in page.ask("save_routine", text="move all parts")["problem"]
    page.send("save_routine", text="put the red parts in A")
    page.wait_for(lambda now: now["routines"] == [{"text": "put the red parts in A", "ai": False}])
    page.send("forget_routine", text="put the red parts in A")
    page.wait_for(lambda now: now["routines"] == [])


def test_a_demo_makes_its_scene_and_starts(page, port):
    listed = json.loads(get(port, "/api/demos"))
    assert {"id", "name", "about", "text", "ai", "group"} == set(listed[0])
    page.send("demo", id="knocked")
    now = page.wait_for(lambda now: now["settings"]["fault"] == "knocked" and now["doing"])
    assert now["settings"]["n_parts"] == 4 and now["settings"]["chaos"] == 0.4
    assert "still working" in page.ask("demo", id="slip")["problem"]
    page.send("stop")
    page.wait_for(lambda now: not now["doing"])
    assert "no such demo" in page.ask("demo", id="magic")["problem"]


def test_a_demo_with_ai_only_shows_its_plan(page):
    reply = page.ask("demo", id="free_wording")
    assert reply == {"plan": None, "text": "clean up the table", "ai": True}
    now = page.wait_for(lambda now: now["settings"]["n_parts"] == 8)
    assert not now["doing"]


def test_the_demo_without_a_planner_moves_parts(page):
    page.send("speed", speed=4.0)
    page.send("demo", id="week1")
    page.wait_for(lambda now: any(p["where"] == "bin A" for p in now["parts"]), timeout=90)


SPEECH = base64.b64encode((3000 * np.sin(np.arange(16_000) / 10)).astype("<i2")).decode()


def test_speech_becomes_a_proposal_and_moves_nothing(page, ear, tmp_path):
    heard = page.ask("hear", sound=SPEECH)["heard"]
    assert heard["text"] == "Move two red parts to A" and heard["fixes"] == [["to", "two"]]
    assert not heard["problem"]
    ear.says = "Bee."
    assert page.ask("hear", sound=SPEECH, options=["A", "B", "Reject"])["heard"]["text"] == "B"
    page.receive()
    assert page.now["doing"] is None and not page.now["board"]["instruction"]
    assert not list(tmp_path.rglob("*.wav"))  # nothing is saved unless you ask for it


def test_when_listening_fails_the_page_says_why(page, ear):
    for ear.says in (VoiceError("Voice is not installed"), RuntimeError("out of memory")):
        heard = page.ask("hear", sound=SPEECH)["heard"]
        assert str(ear.says) in heard["problem"] and not heard["text"]
    assert "That did not work" in page.ask("hear", sound="not sound")["problem"]
    assert page.ask("plan", text="put the red parts in bin A")["plan"]


def test_the_ai_plan_is_shown_first_and_then_followed(page, monkeypatch):
    answers = [["Look", "Red ones to A"], Refused("It could hurt someone."), AIError("no key")]
    started = []

    def preview(text):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(server, "preview", preview)
    monkeypatch.setattr(LiveCell, "instruct", lambda self, *a, **k: started.append((a, k)))
    said = {"text": "tidy up", "ai": True}
    assert page.ask("preview", text="tidy up")["previewed"] == said | {
        "plan": ["Look", "Red ones to A"]}
    assert not started  # still waiting for a yes
    assert "hurt" in page.ask("preview", text="tidy up")["previewed"]["refused"]
    assert "no key" in page.ask("preview", text="tidy up")["previewed"]["problem"]
    for bad in ("Look", [1], ["x" * 501], ["Look"] * 9):
        assert "problem" in page.ask("run", text="tidy up", ai=True, plan=bad)
    page.send("run", text="tidy up", ai=True, plan=["Look"])
    assert page.ask("plan", text="tidy up", ai=True)["ai"]  # everything before it was handled
    assert started == [(("tidy up",), {"ai": True, "plan": ["Look"]})]
