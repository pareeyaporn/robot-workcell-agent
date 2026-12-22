"""Mission control: watch and control the simulated workcell. Run `streamlit run app.py`."""

import random

import streamlit as st

from workcell.layout import BINS
from workcell.live import LiveCell, SceneSettings, View

VIEWS = {
    "Front": "front",
    "Overhead": "overhead",
    "Wrist": "wrist",
    "Free camera": "free",
}

st.set_page_config(page_title="Robot workcell", page_icon="🤖", layout="wide")


@st.cache_resource(on_release=lambda cell: cell.stop())
def live_cell() -> LiveCell:
    return LiveCell()


def new_scene() -> None:
    state = st.session_state
    live_cell().reset(
        SceneSettings(int(state.seed), state.n_parts, state.belt, state.belt_speed / 100,
                      state.interval)
    )


def random_scene() -> None:
    st.session_state.seed = random.randrange(10_000)
    new_scene()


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


cell = live_cell()
scene = cell.wait_until_ready()
loaded = scene.settings

st.title("Robot workcell")

play, restart, speed = st.columns([1, 1, 2], vertical_alignment="bottom")
play.button(
    "Pause" if cell.playing else "Play",
    icon=":material/pause:" if cell.playing else ":material/play_arrow:",
    on_click=toggle_play, type="primary", width="stretch", key="play",
)
restart.button("Restart", icon=":material/replay:", on_click=new_scene, width="stretch",
               key="restart")
cell.speed = speed.segmented_control(
    "Speed", [0.5, 1.0, 2.0, 4.0], default=cell.speed, format_func=lambda s: f"{s:g}×",
    required=True, key="speed",
)

main_view = st.segmented_control(
    "Main view", list(VIEWS), default="Front", required=True, key="main_view"
)
if main_view == "Free camera":
    turn, tilt, zoom = st.columns(3)
    cell.view = View(
        azimuth=turn.slider("Turn", 0, 360, 140, format="%d°", key="turn"),
        elevation=-tilt.slider("Height angle", 5, 89, 28, format="%d°", key="tilt"),
        distance=zoom.slider("Distance", 0.8, 3.5, 2.0, format="%.1f m", key="distance"),
    )


@st.fragment(run_every=0.1)
def live_views() -> None:
    """Everything that changes while the simulation runs."""
    shot = cell.snapshot()
    if shot.error:
        st.error(shot.error)
    if not shot.frames:
        st.info("Starting the simulation…")
        return
    large, small = st.columns([2.2, 1])
    large.image(shot.frames[VIEWS[main_view]], width="stretch",
                caption=f"{main_view} · {shot.time:.1f} s simulated")
    for label in [v for v in ("Front", "Overhead", "Wrist") if v != main_view][:2]:
        small.image(shot.frames[VIEWS[label]], caption=label, width="stretch")
    if st.session_state.get("answers"):
        st.dataframe(list(shot.parts), hide_index=True, width="stretch")


live_views()

with st.container(border=True):
    st.subheader("Arm")
    st.caption("You choose the part and the bin. The arm cannot see yet, so the simulator "
               "tells it where the part is.")
    names = [p["part"] for p in scene.parts]
    described = {p["part"]: f"{p['part']} · {p['color']} {p['shape']}"
                 for p in scene.parts}
    part, target = st.columns(2)
    part.selectbox("Part", names, key="part", format_func=lambda n: described.get(n, n))
    target.segmented_control("Bin", list(BINS), default="A", required=True, key="bin",
                             format_func=str.capitalize)
    one, every, home, cancel = st.columns(4)
    one.button("Pick and place", type="primary", on_click=send_arm, width="stretch",
               key="send", disabled=not names)
    every.button("Do all parts", on_click=send_arm_for_all, width="stretch", key="send_all",
                 disabled=not names)
    home.button("Go home", on_click=cell.home, width="stretch", key="home")
    cancel.button("Clear queue", on_click=cell.cancel_waiting, width="stretch", key="cancel")


@st.fragment(run_every=0.5)
def arm_status() -> None:
    shot = cell.snapshot()
    if shot.doing:
        waiting = f" · {shot.waiting} more in line" if shot.waiting else ""
        st.info(f"Working on: {shot.doing}{waiting}")
    for line in shot.log[:6]:
        st.markdown(("❌ " if "failed" in line else "✅ ") + line)


arm_status()
st.toggle("Show the answer key", key="answers",
          help="The true parts and defects. The robot never gets to see this.")

with st.container(border=True):
    st.subheader("New scene")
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
