"""Mission control: a web page to tell the robot what to do, and watch it work (TASKS.md 4.2).

Run `python -m workcell.server`, then open http://127.0.0.1:8501. The page is in `web/`.

One WebSocket per page carries everything. The page sends small JSON requests, listed in
`Session._requests`. The server sends binary messages: the length of a JSON header (4 bytes), the
header, then the pictures that it lists. Everyone who has the page open watches the same robot,
and the same views.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from workcell.ai import AIError
from workcell.ai_planner import MAX_PLAN, preview
from workcell.bench import INSTRUCTIONS
from workcell.chaos import FAULTS
from workcell.demos import DEMOS
from workcell.layout import BINS
from workcell.live import LiveCell, Snapshot
from workcell.mission import doing, follow
from workcell.offline_planner import Refused, Unclear, explain_plan
from workcell.recording import SceneSettings
from workcell.replay import Player, Scene, saved_jobs
from workcell.routines import Routines
from workcell.views import LABELS, ORBITS
from workcell.voice import Heard, Listener, VoiceError, Whisper, decode, keep, understand

WEB = Path(__file__).parent / "web"
HOSTS = ["127.0.0.1", "localhost"]
SPEEDS = (0.5, 1.0, 2.0, 4.0)
MAX_INSTRUCTION = 500  # characters


class Session:
    """One open page."""

    def __init__(self, socket: WebSocket, live: LiveCell, player: Player,
                 routines: Routines, listener: Listener, recordings: Path | None):
        self._socket = socket
        self._live = live
        self._player = player
        self._routines = routines
        self._listener = listener
        self._recordings = recordings
        self._hearing: asyncio.Task | None = None
        self._previewing: asyncio.Task | None = None
        self._replaying = False
        self._ready = asyncio.Event()  # the page has dealt with the last message
        self._ready.set()
        self._sent: dict[str, str] = {}  # the last value of each part of the header
        self._pictures: dict[str, int] = {}
        self._requests: dict[str, Callable[[dict], Any]] = {
            "next": lambda r: self._ready.set(),
            "plan": self._plan,
            "preview": self._preview,
            "run": self._run,
            "change": lambda r: live.change(_instruction(r)),
            "answer": lambda r: live.answer(_instruction(r)),
            "hear": self._hear,
            "save_routine": self._save_routine,
            "forget_routine": lambda r: routines.forget(str(r["text"])),
            "stop": lambda r: live.stop_job(),
            "put_down": lambda r: live.put_down(_one_of(r["bin"], BINS)),
            "play": self._play,
            "speed": self._speed,
            "views": self._views,
            "turn": self._turn,
            "straighten": self._straighten,
            "scene": self._scene,
            "demo": self._demo,
            "deliver": self._deliver,
            "home": lambda r: live.home(),
            "clear": lambda r: live.cancel_waiting(),
            "live": self._go_live,
            "replay": self._replay,
            "seek": lambda r: player.seek(float(r["time"])),
        }

    async def run(self) -> None:
        sending = asyncio.create_task(self._send())
        try:
            while True:
                request = json.loads(await self._socket.receive_text())
                try:
                    answer = self._requests[request["do"]](request)
                except (KeyError, TypeError, ValueError, AttributeError) as problem:
                    answer = {"problem": f"That did not work: {problem}"}
                if isinstance(answer, dict):
                    await self._socket.send_text(json.dumps(answer))
        except (WebSocketDisconnect, json.JSONDecodeError):
            pass
        finally:
            for task in (sending, self._hearing, self._previewing):
                if task:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect,
                                             RuntimeError):
                        await task

    # --- requests -------------------------------------------------------------------

    def _plan(self, request: dict) -> dict:
        """What an instruction would do. Nothing moves, and no AI is asked."""
        text = _instruction(request)
        if request.get("ai"):
            return {"plan": None, "text": text, "ai": True}
        try:
            return {"plan": explain_plan(text), "text": text, "ai": False}
        except Unclear as unclear:
            return {"question": unclear.question, "text": text, "answers": unclear.answers}
        except Refused as refusal:
            return {"refused": str(refusal), "text": text}

    def _preview(self, request: dict) -> None:
        """Ask the AI for its plan. That costs one call and takes seconds, so the answer comes
        later. Nothing moves."""
        if self._previewing and not self._previewing.done():
            raise ValueError("the AI is still thinking about the last plan")
        self._previewing = asyncio.create_task(self._ask_for_a_plan(_instruction(request)))

    async def _ask_for_a_plan(self, text: str) -> None:
        answer: dict[str, Any] = {"text": text, "ai": True}
        try:
            answer["plan"] = await asyncio.to_thread(preview, text)
        except Refused as refusal:
            answer["refused"] = str(refusal)
        except AIError as problem:
            answer["problem"] = f"No plan: {problem}."
        except Exception as problem:  # the job can still be started without a plan
            answer["problem"] = f"No plan: {problem}"
        await self._socket.send_text(json.dumps({"previewed": answer}))

    def _hear(self, request: dict) -> None:
        """Turn a recording into text. That takes seconds, so the answer comes later. The page
        shows it first: hearing something never moves the robot."""
        if self._hearing and not self._hearing.done():
            raise ValueError("I am still listening to the last recording")
        sound = decode(str(request["sound"]))
        options = [str(option) for option in request.get("options", [])][:10]
        number = int(request.get("number", 0))
        self._hearing = asyncio.create_task(self._understand(sound, options, number))

    async def _understand(self, sound: np.ndarray, options: list[str], number: int) -> None:
        try:
            heard = await asyncio.to_thread(understand, sound, self._listener, options)
            if self._recordings and number:
                await asyncio.to_thread(keep, self._recordings, sound, heard, number)
        except VoiceError as problem:
            heard = Heard(problem=str(problem))
        except Exception as problem:  # whatever the speech model does, typing still works
            heard = Heard(problem=f"Listening failed: {problem}")
        await self._socket.send_text(json.dumps({"heard": asdict(heard)}))

    def _save_routine(self, request: dict) -> dict | None:
        """Only saves what can run as it is, so that one click is enough."""
        text, ai = _instruction(request), request.get("ai") is True
        if not ai:
            try:
                explain_plan(text)
            except Refused:
                return {"problem": "Only an instruction that is clear by itself can be saved. "
                        "Try it with Run first."}
        self._routines.save(text, ai)
        return None

    def _run(self, request: dict) -> None:
        self._replaying = False
        self._live.playing = True
        text, plan = _instruction(request), request.get("plan") or []
        if not isinstance(plan, list) or len(plan) > MAX_PLAN or not all(
                isinstance(step, str) and len(step) <= MAX_INSTRUCTION for step in plan):
            raise ValueError("that is not a plan")
        self._live.instruct(text, ai=request.get("ai") is True, plan=plan)

    def _play(self, request: dict) -> None:
        if self._replaying:
            self._player.play(bool(request["on"]))
        else:
            self._live.playing = bool(request["on"])

    def _speed(self, request: dict) -> None:
        self._live.speed = self._player.speed = float(_one_of(request["speed"], SPEEDS))

    def _choose(self, change: Callable) -> None:
        self._live.choice = self._player.choice = change(self._live.choice)

    def _views(self, request: dict) -> None:
        self._choose(lambda choice: choice.showing(request["main"], request["small"]))

    def _turn(self, request: dict) -> None:
        angles = [float(request[name]) for name in ("azimuth", "elevation", "distance")]
        if not all(abs(angle) < 1e6 for angle in angles):  # also false for NaN
            raise ValueError("not an angle")
        self._choose(lambda choice: choice.turned(request["view"], *angles))

    def _straighten(self, request: dict) -> None:
        orbit = ORBITS[request["view"]]
        self._choose(lambda choice: choice.turned(
            request["view"], orbit.azimuth, orbit.elevation, orbit.distance))

    def _scene(self, request: dict) -> None:
        settings = SceneSettings(
            seed=min(max(int(request["seed"]), 0), 9999),
            n_parts=min(max(int(request["n_parts"]), 1), 10), belt=bool(request["belt"]),
            belt_speed=min(max(float(request["belt_speed"]), 0.02), 0.15),
            spawn_interval=min(max(float(request["spawn_interval"]), 4.0), 30.0),
            chaos=min(max(float(request.get("chaos", 0.0)), 0.0), 0.5),
            fault=_one_of(request.get("fault", "all"), ("all", *FAULTS)))
        self._live.playing = True
        self._live.reset(settings)

    def _demo(self, request: dict) -> dict | None:
        """Make the demo's scene and start its job. One that costs money only shows its plan."""
        demo = next((d for d in DEMOS if d.id == request["id"]), None)
        if demo is None:
            raise ValueError("there is no such demo")
        now = self._live.snapshot()
        if now.doing or now.waiting:
            raise ValueError("the robot is still working. Press Stop first")
        jobs: list[tuple] = []
        if demo.text is None:  # belt parts arrive in between, so take turns
            half = (demo.settings.n_parts + 1) // 2
            jobs = [("deliver", f"part_{i}", "A") for pair in zip(
                range(half), range(half, 2 * half)) for i in pair if i < demo.settings.n_parts]
            jobs.append(("home",))
        elif not demo.ai:
            jobs = [("instruct", demo.text, False)]
        self._replaying = False
        self._live.playing = True
        self._live.reset(demo.settings, *jobs)
        return self._plan({"text": demo.text, "ai": True}) if demo.ai else None

    def _deliver(self, request: dict) -> None:
        bin_name = _one_of(request["bin"], BINS)
        left = [p for p in self._live.snapshot().parts if not p["where"].startswith("bin")]
        if request["part"] != "all":
            left = [p for p in left if p["part"] == request["part"]]
        self._live.playing = True
        for part in sorted(left, key=lambda p: p["where"] == "table"):  # the belt does not wait
            self._live.deliver(part["part"], bin_name)

    def _go_live(self, request: dict) -> None:
        self._replaying = False

    def _replay(self, request: dict) -> None:
        at = request.get("time")
        self._player.open(str(request["job"]), None if at is None else float(at),
                          bool(request.get("play", True)))
        self._replaying = True

    # --- what the page shows --------------------------------------------------------

    async def _send(self) -> None:
        shown: Snapshot | Scene | None = None
        while True:
            shot = self._player.snapshot() if self._replaying else self._live.snapshot()
            if shot is shown or not self._ready.is_set():
                await asyncio.sleep(0.005)
                continue
            shown = shot
            self._ready.clear()
            await self._socket.send_bytes(self._message(shot))

    def _message(self, shot: Snapshot | Scene) -> bytes:
        board = follow(shot.events)
        header: dict[str, Any] = {
            "mode": "live" if isinstance(shot, Snapshot) else "replay",
            "time": round(shot.time, 2), "playing": shot.playing, "error": shot.error,
            "job": shot.job, "main": shot.main, "drawing": shot.drawing,
            "step": shot.step and {
                "tool": shot.step["tool"], "args": shot.step["args"],
                "text": doing(board, shot.step["tool"], shot.step["args"])},
        }
        slow: dict[str, Any] = {"board": {**asdict(board), "per_minute": board.per_minute},
                                "speed": self._live.speed,
                                "routines": self._routines.all,
                                "orbits": {name: asdict(orbit) for name, orbit
                                           in self._live.choice.orbits.items()}}
        if isinstance(shot, Snapshot):
            header |= {"doing": shot.doing, "waiting": shot.waiting, "holding": shot.holding,
                       "question": shot.question}
            slow |= {"parts": shot.parts, "settings": asdict(shot.settings), "log": shot.log}
        else:
            header |= {"start": shot.start, "end": shot.end}
            slow |= {"marks": shot.marks}
        for name, value in slow.items():  # these seldom change
            text = json.dumps(value)
            if self._sent.get(name) != text:
                self._sent[name] = text
                header[name] = value
        pictures = []
        header["pictures"] = []
        for view, frame in shot.frames.items():
            if self._pictures.get(view) != frame.number:
                self._pictures[view] = frame.number
                header["pictures"].append([view, len(frame.jpeg)])
                pictures.append(frame.jpeg)
        text_bytes = json.dumps(header).encode()
        return b"".join([len(text_bytes).to_bytes(4, "big"), text_bytes, *pictures])


def _one_of(value: Any, allowed: Any) -> Any:
    if value not in allowed:
        raise ValueError(f"{value} is not a choice")
    return value


def _instruction(request: dict) -> str:
    text = str(request["text"]).strip()
    if not 0 < len(text) <= MAX_INSTRUCTION:
        raise ValueError(f"an instruction has 1 to {MAX_INSTRUCTION} characters")
    return text


def make_app(jobs: Path, settings: SceneSettings = SceneSettings(), height: int = 720,
             listener: Listener | None = None, recordings: Path | None = None) -> Starlette:
    """The web app. `height` is that of the large view, in pixels. With a folder for `recordings`,
    the page asks for test sentences and saves them there. Otherwise, no speech is saved."""
    listener = listener or Whisper()
    jobs.mkdir(parents=True, exist_ok=True)
    routines = Routines(jobs / "routines.json")

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        app.state.live = LiveCell(settings, save_to=jobs, height=height)
        app.state.player = Player(jobs, height)
        yield
        app.state.live.stop()
        app.state.player.stop()

    async def connect(socket: WebSocket) -> None:
        # Any website that you visit could try to connect to your own computer. Only this page
        # may: it can move the robot, and spend money on AI.
        origin = socket.headers.get("origin")
        if origin is None or urlsplit(origin).netloc != socket.headers.get("host"):
            await socket.close(1008)
            return
        await socket.accept()
        await Session(socket, socket.app.state.live, socket.app.state.player,
                      routines, listener, recordings).run()

    async def list_jobs(request: Request) -> JSONResponse:
        return JSONResponse(await asyncio.to_thread(saved_jobs, jobs))

    async def list_demos(request: Request) -> JSONResponse:
        return JSONResponse([{"id": d.id, "group": d.group, "name": d.name, "about": d.about,
                              "text": d.text, "ai": d.ai} for d in DEMOS])

    async def about_voice(request: Request) -> JSONResponse:
        return JSONResponse({"test": [i.text for i in INSTRUCTIONS] if recordings else []})

    async def list_views(request: Request) -> JSONResponse:
        return JSONResponse([{"view": view, "label": label, "turns": view in ORBITS}
                             for view, label in LABELS.items()])

    return Starlette(
        routes=[WebSocketRoute("/ws", connect), Route("/api/jobs", list_jobs),
                Route("/api/views", list_views), Route("/api/demos", list_demos),
                Route("/api/voice", about_voice),
                Mount("/jobs", StaticFiles(directory=jobs)),
                Mount("/", StaticFiles(directory=WEB, html=True))],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)], lifespan=lifespan)


def main() -> None:
    parser = argparse.ArgumentParser(description="Mission control, in your browser")
    parser.add_argument("--port", type=int, default=8501)
    parser.add_argument("--voice-test", type=Path, metavar="FOLDER",
                        help="ask for ten spoken sentences and save them in this folder")
    args = parser.parse_args()
    port = args.port
    jobs = Path(os.environ.get("WORKCELL_JOBS", "outputs/jobs"))
    print(f"Mission control: http://127.0.0.1:{port}  (Ctrl+C stops it)")
    # Only this computer can connect.
    if args.voice_test:
        print(f"Voice test: the sentences you say are saved in {args.voice_test}")
    uvicorn.run(make_app(jobs, recordings=args.voice_test), host="127.0.0.1", port=port,
                log_level="warning", ws_per_message_deflate=False, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
