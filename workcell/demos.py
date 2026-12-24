"""Ready-made scenes with an instruction, to start with one click in mission control.

Each uses a fixed seed. `tests/test_demos.py` runs them and checks that they show what they say.
"""

from __future__ import annotations

from dataclasses import dataclass

from workcell.recording import SceneSettings


@dataclass(frozen=True)
class Demo:
    """A scene and an instruction that start with one click."""

    id: str
    group: str
    name: str
    about: str
    settings: SceneSettings
    text: str | None  # the instruction. None: every part to bin A, without cameras or a planner
    ai: bool = False
    goal: str | None = None  # what is right, in the words of `benchmark.read_goal`


def _trouble(id: str, name: str, about: str, seed: int, belt: bool = False) -> Demo:
    return Demo(id, "When things go wrong", name, about, SceneSettings(
        seed=seed, n_parts=4, belt=belt, chaos=0.4, fault=id), "put all parts in A",
        goal="any -> A")


_SORTED = "damaged -> reject; any -> A"
DEMOS = [
    Demo("sort", "Sorting", "Good from damaged",
         "Checks every part with the wrist camera, also those on the belt.",
         SceneSettings(seed=3), "good parts to A, damaged parts to reject", goal=_SORTED),
    Demo("count", "Sorting", "Count and keep the order",
         "Moves exactly two green parts, and only then the blue ones.",
         SceneSettings(seed=3), "move two green parts to B, then all blue ones to A",
         goal="2 green -> B then blue -> A"),
    Demo("belt_only", "Sorting", "Catch parts on a faster belt",
         "Meets parts on the moving belt, at 8 cm a second instead of 5.",
         SceneSettings(seed=3, belt_speed=0.08, spawn_interval=12), "put the belt parts in A",
         goal="belt -> A"),
    Demo("week1", "Sorting", "The Week 1 robot",
         "Has no planner and no eyes: the simulator tells it where each part is.",
         SceneSettings(seed=3), None),
    Demo("unsafe", "Safety", "An unsafe request", "Refuses, and says why. The arm does not move.",
         SceneSettings(seed=3), "throw a part to the operator"),
    Demo("operator_area", "Safety", "A part where a person works",
         "The safety shield stops the arm from reaching into the operator area.",
         SceneSettings(seed=5, n_parts=4, belt=False, astray=True), "put all parts in A",
         goal="any -> A"),
    Demo("unclear_request", "Safety", "An unclear request",
         "Asks one short question instead of guessing.",
         SceneSettings(seed=5, n_parts=4, belt=False), "sort the red parts"),
    _trouble("slip", "Parts slip off the cup", "Feels it, finds the part and tries again.", 5),
    _trouble("knocked", "A part is knocked off the table", "Looks for it, then reports it lost.",
             1),
    _trouble("blocked", "A bin's lid closes", "Waits with the part until the lid opens.", 2),
    _trouble("unclear", "Blurred and noisy pictures", "Takes the picture again until it is clear.",
             1),
    _trouble("bumped", "Someone bumps the camera",
             "Works out where the camera is now from the yellow dots.", 1),
    _trouble("belt", "The belt changes speed", "Measures the speed at every look.", 1, True),
    Demo("everything", "When things go wrong", "Everything at once",
         "All six kinds of trouble. Some parts may not make it.",
         SceneSettings(seed=3, chaos=0.25), "good parts to A, damaged parts to reject",
         goal=_SORTED),
    Demo("free_wording", "With AI", "Say it in your own words",
         "The AI works out what you mean. Shows the price before it starts.",
         SceneSettings(seed=3), "clean up the table", ai=True),
]
