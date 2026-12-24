"""What the dashboard's cameras show, and what is drawn on them (TASKS.md 4.2).

This is for people watching. The robot's own images come from `Cell.render`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import cv2
import mujoco
import numpy as np

from workcell.layout import (
    BIN_HALF_WIDTH,
    BIN_WALL_HEIGHT,
    BINS,
    PART_HALF_HEIGHT,
    Numbers,
)
from workcell.perception import Camera
from workcell.scene import Workcell

FOVY = np.radians(45)  # of free cameras, MuJoCo's default
FREE_VIEW_NEAREST, FREE_VIEW_FURTHEST = 0.5, 3.5  # meters
JPEG_QUALITY = 82


@dataclass(frozen=True)
class Orbit:
    """A camera on a sphere around the point it looks at. Angles in degrees, meters."""

    lookat: tuple[float, float, float]
    distance: float
    azimuth: float
    elevation: float

    def turned(self, azimuth: float, elevation: float, distance: float) -> Orbit:
        """The same target from elsewhere, never from below the table or inside the arm."""
        return replace(
            self, azimuth=azimuth % 360, elevation=min(max(elevation, -89.0), -3.0),
            distance=min(max(distance, FREE_VIEW_NEAREST), FREE_VIEW_FURTHEST))

    def for_mujoco(self) -> mujoco.MjvCamera:
        """This angle as a camera of the simulator."""
        camera = mujoco.MjvCamera()
        camera.type = mujoco.mjtCamera.mjCAMERA_FREE
        camera.lookat[:] = self.lookat
        camera.distance, camera.azimuth, camera.elevation = (
            self.distance, self.azimuth, self.elevation)
        return camera

    def for_drawing(self, size: tuple[int, int]) -> Camera:
        """The same angle, to work out where to draw on the picture."""
        turn, tilt = np.radians(self.azimuth), np.radians(self.elevation)
        forward = np.array([np.cos(tilt) * np.cos(turn), np.cos(tilt) * np.sin(turn),
                            np.sin(tilt)])
        right = np.array([np.sin(turn), -np.cos(turn), 0.0])
        rotation = np.column_stack([right, np.cross(right, forward), -forward])
        return Camera(np.array(self.lookat) - self.distance * forward, rotation, FOVY, size)


ORBITS = {
    "front": Orbit((0.26, 0.03, 0.22), 1.68, 145.0, -23.8),
    "side": Orbit((0.42, 0.06, 0.22), 1.6, 90.0, -20.0),
    "belt": Orbit((0.6, 0.1, 0.14), 1.3, 198.0, -24.0),
    "bins": Orbit((0.55, 0.14, 0.16), 1.35, 302.0, -28.0),
    "follow": Orbit((0.4, 0.0, 0.2), 0.85, 140.0, -22.0),  # its target moves with the gripper
}
LABELS = {"front": "Front", "side": "Side", "belt": "Belt", "bins": "Bins",
          "follow": "Follow the arm", "overhead": "What it sees", "wrist": "Wrist"}


@dataclass(frozen=True)
class Choice:
    """Which views to draw: one large, up to three small."""

    main: str = "front"
    small: tuple[str, ...] = ("overhead", "wrist")
    orbits: Mapping[str, Orbit] = field(default_factory=lambda: dict(ORBITS))

    def showing(self, main: str, small: list[str]) -> Choice:
        """The same choice with other views on show."""
        if main not in LABELS or any(view not in LABELS for view in small):
            raise ValueError("no such view")
        others = [view for view in dict.fromkeys(small) if view != main]
        return replace(self, main=main, small=tuple(others[:3]))

    def turned(self, view: str, azimuth: float, elevation: float, distance: float) -> Choice:
        """The same choice with one view turned, tilted or zoomed."""
        if view not in ORBITS:
            raise ValueError("this view cannot be turned")
        orbit = self.orbits[view].turned(azimuth, elevation, distance)
        return replace(self, orbits={**self.orbits, view: orbit})


@dataclass(frozen=True)
class Frame:
    """One picture for the page."""

    jpeg: bytes
    number: int  # goes up with every picture drawn, so that each is sent only once


class Painter:
    """Draws the chosen views of one cell. Use it on the thread that owns the cell."""

    def __init__(self, cell: Workcell, height: int = 720):
        self._cell = cell
        self._height = height
        self._frames: dict[str, Frame] = {}
        self._drawn: Choice | None = None
        self._count = 0
        self._target = np.array(ORBITS["follow"].lookat)

    def draw(self, choice: Choice,
             on_overhead: Callable[[np.ndarray, Camera], np.ndarray] | None = None,
             ) -> dict[str, Frame]:
        """The large view is always new. The small ones take turns, which saves time."""
        self._follow_gripper()
        if self._drawn is None or (choice.main, choice.small) != (
                self._drawn.main, self._drawn.small):
            self._frames = {}
        self._drawn = choice
        small = [view for view in choice.small if view not in self._frames]
        if not small and choice.small:
            small = [min(choice.small, key=lambda view: self._frames[view].number)]
        for view in [choice.main, *small]:
            self._count += 1
            image = self._render(choice, view, on_overhead)
            self._frames[view] = Frame(jpeg(image), self._count)
        return dict(self._frames)

    def picture(self, choice: Choice, on_overhead: Callable | None = None) -> np.ndarray:
        """Only the large view, as an image."""
        self._follow_gripper()
        return self._render(choice, choice.main, on_overhead)

    def camera(self, choice: Choice) -> Camera | None:
        """The large view's camera, for drawing on it. None if there is nothing to draw on."""
        size = self._size(choice, choice.main)
        if choice.main == "wrist":
            return None
        if choice.main == "overhead":
            return Camera(*self._cell.camera_calibration("overhead"), size)
        return self._orbit(choice, choice.main).for_drawing(size)

    def _size(self, choice: Choice, view: str) -> tuple[int, int]:
        if view != choice.main:
            return self._height * 5 // 9 // 4 * 4, self._height * 5 // 12 // 2 * 2
        wide = view in ORBITS
        return self._height * (16 if wide else 12) // 9, self._height

    def _orbit(self, choice: Choice, view: str) -> Orbit:
        orbit = choice.orbits[view]
        if view == "follow":
            x, y, z = map(float, self._target)
            return replace(orbit, lookat=(x, y, z))
        return orbit

    def _follow_gripper(self) -> None:
        gripper = self._cell.data.camera("wrist").xpos - (0, 0, 0.06)
        away = gripper - self._target
        self._target += away * (1.0 if np.linalg.norm(away) > 0.3 else 0.1)

    def _render(self, choice: Choice, view: str, on_overhead: Callable | None) -> np.ndarray:
        size = self._size(choice, view)
        if view in ORBITS:
            return self._cell.render(self._orbit(choice, view).for_mujoco(), *size)
        image = self._cell.render(view, *size)
        if view == "overhead" and on_overhead is not None:
            return on_overhead(image, Camera(*self._cell.camera_calibration(view), size))
        return image


def jpeg(image: np.ndarray) -> bytes:
    """A picture as JPEG data."""
    done, data = cv2.imencode(".jpg", image[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    assert done
    return data.tobytes()


def drawing(camera: Camera, label: str, part: Any = None, path: Numbers = (),
            bin_name: str | None = None) -> dict:
    """What to draw on a view: a box around a part, the path of the cup, and a bin.

    `part` is the center of the part and `path` the points that the cup will pass, both in
    meters. The result is in image heights from the center, so that it fits any screen size.
    """
    width, height = camera.size
    result: dict = {"label": label}

    def project(points: Any) -> list[list[float]] | None:
        points = np.atleast_2d(np.asarray(points, dtype=float))
        if len(points) == 0 or (camera.depth(points) < 0.05).any():
            return None  # behind the camera
        pixels = (camera.to_pixels(points) + 0.5 - (width / 2, height / 2)) / height
        return pixels.round(4).tolist()

    if part is not None:
        half = PART_HALF_HEIGHT
        corners = project([np.add(part, (x, y, z)) for x in (-half, half)
                           for y in (-half, half) for z in (-half, half)])
        if corners:
            xs, ys = zip(*corners)
            result["box"] = [min(xs), min(ys), max(xs), max(ys)]
    if len(path) > 1:
        result["path"] = project(path)
    if bin_name:
        (x, y), half = BINS[bin_name].center, BIN_HALF_WIDTH
        result["bin"] = project([(x + dx * half, y + dy * half, BIN_WALL_HEIGHT)
                                 for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
    return {key: value for key, value in result.items() if value}
