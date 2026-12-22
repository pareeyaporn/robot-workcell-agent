"""Mission control: tell the robot what to do, and watch it work. Run `streamlit run app.py`."""

import os
import random
from pathlib import Path

import streamlit as st

from workcell.layout import BINS
from workcell.live import LiveCell, SceneSettings, View
from workcell.mission import Board, follow, read_log

VIEWS = {"Front": "front", "Overhead": "overhead", "Wrist": "wrist", "Free camera": "free"}
EXAMPLES = [
    "good blue parts to B, damaged to reject",
    "put the red parts in bin A",
    "move two green parts to B, then all blue ones to A",
    "throw a part to the operator",
]
MARKS = {"ok": "✅", "failed": "❌", "recovered": "🔁", "blocked": "🛡️", "thinking": "💭",
         "stopped": "🛑"}
STATES = {"running": "Working", "done": "Done", "unfinished": "Not finished",
          "refused": "Refused", "stopped": "Stopped"}
JOBS = Path(os.environ.get("WORKCELL_JOBS", "outputs/jobs"))

st.set_page_config(page_title="Mission control", page_icon="🤖", layout="wide")


@st.cache_resource(on_release=lambda cell: cell.stop())
def live_cell() -> LiveCell:
    return LiveCell(save_to=JOBS)


# --- what the buttons do ------------------------------------------------------------------


def new_scene() -> None:
    state = st.session_state
    live_cell().reset(
        SceneSettings(int(state.seed), state.n_parts, state.belt, state.belt_speed / 100,
                      state.interval)
    )


def random_scene() -> None:
    st.session_state.seed = random.randrange(10_000)
    new_scene()


def use_example() -> None:
    if st.session_state.example:
        st.session_state.instruction = st.session_state.example


def run_instruction() -> None:
    text = st.session_state.instruction.strip()
    if text.lower().rstrip("!. ") == "stop":
        live_cell().stop_job()
        return
    # Clicks in quick succession arrive together, in no particular order: Stop always wins.
    if text and not st.session_state.stop:
        cell = live_cell()
        st.session_state.was_paused = not cell.playing
        cell.playing = True
        cell.instruct(text, ai=st.session_state.ai)


def send_arm() -> None:
    live_cell().deliver(st.session_state.part, st.session_state.bin)


def send_arm_for_all() -> None:
    shot = live_cell().snapshot()
    # Belt parts first: they do not wait.
    for part in sorted(shot.parts, key=lambda p: p["where"] == "table"):
        if not part["where"].startswith("bin"):
            live_cell().deliver(part["part"], st.session_state.bin)


def toggle_play() -> None:
    cell = live_cell()
    cell.playing = not cell.playing


# --- parts of the page, for running and for saved jobs ------------------------------------


def show_scores(board: Board) -> None:
    tiles = st.columns(6)
    tiles[0].metric("Job", STATES[board.state] if board.instruction else "Ready")
    tiles[1].metric("Parts sorted", board.placed)
    rate = board.per_minute
    tiles[2].metric("Parts per minute", f"{rate:.1f}" if rate else "–",
                    help="Simulated minutes, from the start of the job.")
    tiles[3].metric("Damaged found", board.damaged)
    tiles[4].metric("Recovered", board.recovered,
                    help="Steps that failed at first and worked on a later try.")
    tiles[5].metric("Blocked by safety", board.blocked,
                    help="Motions that the safety shield refused.")


def show_steps(board: Board, folder: Path | None = None) -> None:
    steps, parts = st.columns([1.2, 1])
    with steps.container(border=True, height=330):
        st.markdown("**Steps**, newest first")
        for step in reversed(board.steps):
            st.markdown(f"{MARKS[step.mark]} `{step.time:6.1f} s` {step.text}")
        if not board.steps:
            st.caption("No steps yet.")
    with parts.container(border=True, height=330):
        st.markdown("**Parts**, as the robot sees them")
        if board.parts:
            st.dataframe(list(board.parts.values()), hide_index=True, width="stretch")
    if board.summary:
        show = {"done": st.success, "refused": st.warning}.get(board.state, st.info)
        show(board.summary)


def replay_page() -> None:
    """Step through a saved job."""
    saved = sorted([*JOBS.glob("*/job.jsonl"), *JOBS.parent.glob("*.jsonl")],
                   key=lambda p: p.stat().st_mtime, reverse=True)
    if not saved:
        st.info("No saved jobs yet. Every instruction you run in Live is saved here.")
        return

    def name(path: Path) -> str:
        events = read_log(path)
        what = events[0].get("instruction", "?") if events else "empty"
        return f"{path.parent.name if path.name == 'job.jsonl' else path.stem} · {what}"

    path = st.selectbox("Saved job", saved, format_func=name, key="saved_job")
    events = read_log(path)
    if not events:
        st.warning("This job has no steps.")
        return
    playing = st.toggle("Play", key="replay_play", help="Moves on by one step at a time.")

    place = st.container()

    @st.fragment(run_every=0.7 if playing else None)
    def one_step() -> None:
        state = st.session_state
        if state.get("replay_of") != str(path):
            state.replay_of, state.replay_step = str(path), 1
        elif playing and state.replay_step < len(events):
            state.replay_step += 1
        if len(events) > 1:
            st.slider("Step", 1, len(events), key="replay_step")
        number = state.replay_step
        board = follow(events[:number])
        show_scores(board)
        views = [(path.with_name(f"step_{number:03}_{view}.jpg"), label)
                 for view, label in (("front", "Front"), ("seen", "What the robot has found"))]
        images = [s.image for s in board.steps if s.image]
        if images:
            views.append((path.parent / images[-1], "Last close-up"))
        views = [(file, label) for file, label in views if file.exists()]
        if views:
            for column, (file, label) in zip(st.columns([1.3, 1.3, 1]), views):
                column.image(str(file), caption=label, width="stretch")
        show_steps(board)

    with place:
        one_step()


# --- the page -----------------------------------------------------------------------------

cell = live_cell()
scene = cell.wait_until_ready()
loaded = scene.settings

# A live section redraws itself at its position on the page, and Streamlit's page goes blank if
# that position does not exist at that moment. So every run first makes the same places, whatever
# is shown, and each live section gets a place of its own.
top, command, status, controls, cameras, details, more, replay = (
    st.container() for _ in range(8))

st.html("<style>.block-container {padding-top: 4.5rem}</style>")
title, mode = top.columns([3, 1], vertical_alignment="center")
title.header("Mission control")
page = mode.segmented_control("Page", ["Live", "Replay"], default="Live", required=True,
                              key="page", label_visibility="collapsed", width="stretch")
if page == "Replay":
    with replay:
        replay_page()
    st.stop()

@st.fragment  # so that a click redraws only this, and Stop acts at once
def command_box() -> None:
    if st.session_state.pop("was_paused", False):
        st.rerun()  # the Play button has to change too
    text, run, stop = st.columns([5, 1, 1], vertical_alignment="bottom")
    text.text_input("What should the robot do?", key="instruction",
                    placeholder="For example: good parts to A, damaged parts to reject")
    run.button("Run", type="primary", icon=":material/send:", on_click=run_instruction,
               width="stretch", key="run")
    stop.button("Stop", icon=":material/stop_circle:", on_click=cell.stop_job, width="stretch",
                key="stop", help="Halts the arm at once. It keeps hold of a part it carries.")
    examples, planner = st.columns([5, 2], vertical_alignment="center")
    examples.pills("Examples", EXAMPLES, key="example", on_change=use_example,
                   label_visibility="collapsed")
    planner.toggle("Use the AI planner", key="ai",
                   help="Understands freer wording. Calls are billed to your Claude developer "
                        "account: about 4 cents per instruction when measured, plus the "
                        "close-ups. Without it, the offline planner understands common wording, "
                        "for free.")


with command.container(border=True):
    command_box()


@st.fragment(run_every=0.5)
def job_status() -> None:
    shot = cell.snapshot()
    scores, message = st.container(), st.container()
    with scores:
        show_scores(follow(shot.events))
    if shot.doing:
        step = f" · now: {shot.step}" if shot.step else ""
        waiting = f" · {shot.waiting} more in line" if shot.waiting else ""
        message.info(f"Working on: {shot.doing}{step}{waiting}")
    elif shot.holding:
        message.warning("The arm is still holding a part. Choose a bin for it.")
        for column, name in zip(message.columns(len(BINS)), BINS):
            column.button(name.capitalize(), key=f"put_{name}", width="stretch",
                          on_click=cell.put_down, args=(name,))
    else:
        last = shot.log[0] if shot.log else ""
        mark = "❌" if "failed" in last else "🛑" if last.startswith("stopped") else "✅"
        message.caption(f"{mark} {last}" if last else "Ready for an instruction.")


with status:
    job_status()

play, restart, speed, views = controls.columns([1, 1, 1.6, 2.4], vertical_alignment="bottom")
play.button(
    "Pause" if cell.playing else "Play",
    icon=":material/pause:" if cell.playing else ":material/play_arrow:",
    on_click=toggle_play, width="stretch", key="play",
)
restart.button("Restart", icon=":material/replay:", on_click=new_scene, width="stretch",
               key="restart")
cell.speed = speed.segmented_control(
    "Speed", [0.5, 1.0, 2.0, 4.0], default=cell.speed, format_func=lambda s: f"{s:g}×",
    required=True, key="speed",
)
main_view = views.segmented_control(
    "Main view", list(VIEWS), default="Front", required=True, key="main_view"
)
if main_view == "Free camera":
    turn, tilt, zoom = controls.columns(3)
    cell.view = View(
        azimuth=turn.slider("Turn", 0, 360, 140, format="%d°", key="turn"),
        elevation=-tilt.slider("Height angle", 5, 89, 28, format="%d°", key="tilt"),
        distance=zoom.slider("Distance", 0.8, 3.5, 2.0, format="%.1f m", key="distance"),
    )


@st.fragment(run_every=0.1)
def live_views() -> None:
    """The cameras."""
    shot = cell.snapshot()
    if shot.error:
        st.error(shot.error)
    if not shot.frames:
        st.info("Starting the simulation…")
        return

    def picture(view: str) -> tuple[bytes, str]:
        if view == "Overhead" and "seen" in shot.frames:
            return shot.frames["seen"], "Overhead, with the parts the robot has found"
        if view == "Wrist" and shot.close_up and view != main_view:
            return shot.close_up, "Last close-up from the wrist camera"
        return shot.frames[VIEWS[view]], view

    large, small = st.columns([2.2, 1])
    image, caption = picture(main_view)
    large.image(image, width="stretch", caption=f"{caption} · {shot.time:.1f} s simulated")
    for view in [v for v in ("Overhead", "Wrist", "Front") if v != main_view][:2]:
        image, caption = picture(view)
        small.image(image, caption=caption, width="stretch")
    if st.session_state.get("answers"):
        st.dataframe(list(shot.parts), hide_index=True, width="stretch")


with cameras:
    live_views()


@st.fragment(run_every=0.5)
def job_steps() -> None:
    show_steps(follow(cell.snapshot().events))


with details:
    job_steps()
more.toggle("Show the answer key", key="answers",
          help="The true parts and defects. The robot never gets to see this.")

with more.expander("Scene"):
    st.caption("Changing any of these starts a new scene.")
    seed, parts, belt_speed = st.columns(3)
    seed.number_input("Seed", 0, 9999, loaded.seed, key="seed", on_change=new_scene,
                      help="The same seed always gives the same parts.")
    parts.slider("Parts", 1, 10, loaded.n_parts, key="n_parts", on_change=new_scene)
    belt_on = st.session_state.get("belt", loaded.belt)
    belt_speed.slider("Belt speed (cm/s)", 2, 15, round(loaded.belt_speed * 100),
                      key="belt_speed", on_change=new_scene, disabled=not belt_on)
    interval, toggle, surprise = st.columns(3, vertical_alignment="center")
    interval.slider("Seconds between belt parts", 4, 30, round(loaded.spawn_interval),
                    key="interval", on_change=new_scene, disabled=not belt_on,
                    help="The arm needs about 9 seconds per part.")
    toggle.toggle("Conveyor", loaded.belt, key="belt", on_change=new_scene,
                  help="When on, half of the parts arrive on the belt.")
    surprise.button("Random scene", icon=":material/casino:", on_click=random_scene,
                    width="stretch", key="random")

with more.expander("Move parts by hand"):
    st.caption("You choose the part and the bin. The robot does not use its cameras here: the "
               "simulator tells it where the part is.")
    names = [p["part"] for p in scene.parts]
    described = {p["part"]: f"{p['part']} · {p['color']} {p['shape']}"
                 for p in scene.parts}
    part, target = st.columns(2)
    part.selectbox("Part", names, key="part", format_func=lambda n: described.get(n, n))
    target.segmented_control("Bin", list(BINS), default="A", required=True, key="bin",
                             format_func=str.capitalize)
    one, every, home, cancel = st.columns(4)
    one.button("Pick and place", on_click=send_arm, width="stretch", key="send",
               disabled=not names)
    every.button("Do all parts", on_click=send_arm_for_all, width="stretch", key="send_all",
                 disabled=not names)
    home.button("Go home", on_click=cell.home, width="stretch", key="home")
    cancel.button("Clear queue", on_click=cell.cancel_waiting, width="stretch", key="cancel")
