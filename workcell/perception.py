"""Part detection and tracking from camera images only (TASKS.md 2.1).

Finds parts in the overhead image and tracks them over time. Checking them for damage is in
inspection.py. The inputs are the image, the camera's calibration, the fixed layout of the cell,
the known sizes of the parts, and the robot's own joint angles. Never true part positions.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import combinations

import cv2
import numpy as np

from workcell.layout import (
    BELT_HALF_WIDTH,
    BELT_TOP,
    BELT_X,
    BELT_Y,
    BIN_HALF_WIDTH,
    BIN_WALL_HEIGHT,
    BINS,
    COLORS,
    CUBE_HALF_WIDTH,
    CYLINDER_RADIUS,
    FEEDER_Y,
    LID_HEIGHT,
    MARK_RADIUS,
    MARKS,
    PART_HALF_HEIGHT,
    Numbers,
)

IMAGE_SIZE = (1280, 960)  # width, height
# Hue ranges on OpenCV's 0-180 scale.
HUES = {"red": ((0, 12), (168, 180)), "green": ((45, 88),), "blue": ((104, 130),)}
MIN_SATURATION = 90
MIN_VALUE = 30
MAX_GRAIN = 20.0  # see is_clear
MIN_SHARPNESS = 25.0
CLEAR_SCORE = 0.90  # below this in every view, the arm may be covering some of the part
PAIR_SCORE = 0.80  # the same for two parts that touch, with both drawn
ON_A_WALL = 0.97  # how much of a part on a bin's wall has to be seen
EVEN = 0.8  # how much of its top has to have the same shade
MIN_SCORE = 0.80  # overlap between what is seen and what a whole part would look like
VISIBLE_Y = FEEDER_Y[1] + 0.025  # parts are fully out of the feeder from here
BELT_END = BELT_Y[1] - 0.02  # the center of a part resting against the stop


class Camera:
    """Converts between pixels and positions in the cell."""

    def __init__(self, position: Numbers, rotation: Numbers, fovy: float,
                 size: tuple[int, int] = IMAGE_SIZE) -> None:
        self.position = np.asarray(position)
        self._rotation = np.asarray(rotation)  # columns: right, up, backward
        self.size = size
        self._focal = size[1] / 2 / np.tan(fovy / 2)

    def moved_to(self, points: np.ndarray, pixels: np.ndarray) -> Camera:
        """The same camera, but where it must be to see these points at these pixels."""
        flip = np.diag([1.0, -1.0, -1.0])  # OpenCV: right, down, forward
        turn, _ = cv2.Rodrigues(flip @ self._rotation.T)
        shift = -(flip @ self._rotation.T) @ self.position
        lens = np.array([[self._focal, 0, self.size[0] / 2 - 0.5],
                         [0, self._focal, self.size[1] / 2 - 0.5], [0, 0, 1]])
        _, turn, shift = cv2.solvePnP(points.astype(float), pixels.astype(float), lens, None,
                                      turn, shift.reshape(3, 1), useExtrinsicGuess=True)
        inverse = cv2.Rodrigues(turn)[0].T
        moved = copy.copy(self)
        moved.position, moved._rotation = -(inverse @ shift)[:, 0], inverse @ flip
        return moved

    def to_pixels(self, points: np.ndarray) -> np.ndarray:
        """Where points in the cell appear in the image."""
        local = (np.atleast_2d(points) - self.position) @ self._rotation
        scale = self._focal / -local[:, 2]
        return np.stack([self.size[0] / 2 + local[:, 0] * scale - 0.5,
                         self.size[1] / 2 - local[:, 1] * scale - 0.5], axis=1)

    def depth(self, points: np.ndarray) -> np.ndarray:
        """How far in front of the camera points are. Negative if behind it."""
        return -((np.atleast_2d(points) - self.position) @ self._rotation)[:, 2]

    def to_plane(self, pixel: Numbers, height: float) -> np.ndarray:
        """The (x, y) where the line of sight through a pixel crosses a height."""
        local = np.array([(pixel[0] + 0.5 - self.size[0] / 2) / self._focal,
                          -(pixel[1] + 0.5 - self.size[1] / 2) / self._focal, -1.0])
        ray = self._rotation @ local
        return (self.position + ray * (height - self.position[2]) / ray[2])[:2]


MOVED = 1.5  # pixels between where the marks are and should be, on average, that mean a bump


def is_clear(image: np.ndarray) -> bool:
    """Whether an overhead image is sharp and free of heavy noise."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY).astype(np.float32)
    return grain(gray) < MAX_GRAIN and sharpness(gray) > MIN_SHARPNESS


def grain(gray: np.ndarray) -> float:
    """How much neighboring pixels differ on plain surfaces."""
    return float(np.median(np.abs(cv2.Laplacian(gray, cv2.CV_32F))))


def sharpness(gray: np.ndarray) -> float:
    """The steepest edges, such as those of the bins and the belt."""
    return float(np.percentile(np.abs(np.diff(gray, axis=1)), 99.8))


def check_camera(image: np.ndarray, camera: Camera) -> Camera | None:
    """Where the overhead camera is now, by the marks on the table. None if it has not moved, or
    if too few marks can be seen."""
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    yellow = cv2.inRange(hsv, (18, 110, 60), (36, 255, 255))
    points = np.array([(x, y, 0.0) for x, y in MARKS])
    seen = []
    for expected, scale in zip(camera.to_pixels(points),
                               camera.size[1] / (2 * camera.depth(points))):
        x, y = np.round(expected).astype(int)
        left, top = max(x - 45, 0), max(y - 45, 0)
        area = np.pi * (MARK_RADIUS * scale * 2.246) ** 2  # focal length / half the height
        _, _, stats, centers = cv2.connectedComponentsWithStats(yellow[top:y + 46, left:x + 46])
        fits = [centers[i] + (left, top) for i in range(1, len(stats))
                if 0.6 * area < stats[i, cv2.CC_STAT_AREA] < 1.5 * area]
        seen.append(fits[0] if len(fits) == 1 else (np.nan, np.nan))
    found = np.array(seen)
    known = ~np.isnan(found[:, 0])
    if known.sum() < 4:
        return None
    off = np.linalg.norm(found[known] - camera.to_pixels(points[known]), axis=1)
    return camera.moved_to(points[known], found[known]) if off.mean() > MOVED else None


def lid_closed(image: np.ndarray, camera: Camera, center: tuple[float, float]) -> bool:
    """Whether a wrist image shows a closed lid on a bin, and not its dark inside."""
    grid = np.linspace(-0.06, 0.06, 9)
    points = np.array([(center[0] + x, center[1] + y, LID_HEIGHT) for x in grid for y in grid])
    pixels = np.round(camera.to_pixels(points)).astype(int)
    inside = ((pixels >= 0) & (pixels < camera.size)).all(axis=1) & (camera.depth(points) > 0)
    if inside.sum() < 10:
        return False
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)[pixels[inside, 1], pixels[inside, 0]]
    # A held part can cover over half of the lid, but nothing in an open bin is this pale.
    return bool(((hsv[:, 1] < 60) & (hsv[:, 2] > 120)).mean() > 0.2)


SAME_TINT = 0.03  # how much the shares of red, green and blue differ within one part
TOP_OR_SIDE = 0.45  # what is darker than this share of the top's middle is not the top


def looks_like_a_cube(image: np.ndarray, camera: Camera, x: float, y: float, top: float,
                      color: str) -> float:
    """Tell the shape of a part in a wrist image, from the outline of its top face.

    Above 0 for a cube and below 0 for a cylinder; near 0, it is not clear. (x, y) may be up to
    a centimeter off, as parts that crowd at the end of the belt push each other around.
    """
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    mask = np.zeros(hsv.shape[:2], bool)
    for low, high in HUES[color]:
        mask |= cv2.inRange(hsv, (low, MIN_SATURATION, MIN_VALUE), (high, 255, 255)) > 0
    angles = np.linspace(0, 2 * np.pi, 48, endpoint=False)

    def pixels_at(across: np.ndarray, along: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        points = np.column_stack([across.ravel(), along.ravel(), np.full(across.size, top)])
        pixels = np.round(camera.to_pixels(points)).astype(int)
        inside = ((pixels >= 0) & (pixels < camera.size)).all(axis=1)
        return np.where(inside[:, None], pixels, 0), inside

    # Only this part's own tint counts: a neighbor of the same color has a slightly other one.
    middle, _ = pixels_at(x + 0.006 * np.cos(angles), y + 0.006 * np.sin(angles))
    tints = image.astype(np.float32) + 1
    tints /= tints.sum(axis=2, keepdims=True)
    paint = np.median(tints[middle[:, 1], middle[:, 0]], axis=0)
    same = np.abs(tints - paint).max(axis=2) < SAME_TINT
    # In the sun, the strongest color can be brighter than an image can show. Its share is then
    # too low, but the other two still compare as they do in the shade.
    strongest = int(paint.argmax())
    one, two = (tints[..., c] for c in range(3) if c != strongest)
    paint_one, paint_two = (paint[c] for c in range(3) if c != strongest)
    alike = np.abs(one / (one + two) - paint_one / (paint_one + paint_two)) < SAME_TINT
    too_bright = image[..., strongest] == 255
    if too_bright[middle[:, 1], middle[:, 0]].mean() > 0.5:
        same |= alike & (tints[..., strongest] > paint[strongest])
    else:
        same |= alike & too_bright & (tints[..., strongest] < paint[strongest])
    # Its sides can be seen too, but they are much darker than its top is, even in a shadow.
    value = hsv[..., 2].astype(float)
    mask &= same & (value > TOP_OR_SIDE * np.median(value[middle[:, 1], middle[:, 0]]))

    steps = np.linspace(-0.012, 0.012, 9)
    shifts = np.array([(dx, dy) for dx in steps for dy in steps])

    def share(radius: np.ndarray) -> np.ndarray:  # for every shift
        across = x + shifts[:, :1] + radius * np.cos(angles)
        along = y + shifts[:, 1:] + radius * np.sin(angles)
        pixels, inside = pixels_at(across, along)
        colored = (mask[pixels[:, 1], pixels[:, 0]] & inside).reshape(across.shape)
        return colored.sum(axis=1) / np.maximum(inside.reshape(across.shape).sum(axis=1), 1)

    def fit(radius: np.ndarray) -> float:  # colored just inside the outline, but not outside it
        return float((share(0.9 * radius) - share(1.12 * radius)).max())

    def square(yaw: float) -> np.ndarray:
        corner = (angles - yaw + np.pi / 4) % (np.pi / 2) - np.pi / 4
        return CUBE_HALF_WIDTH / np.cos(corner)

    cube = max(fit(square(np.radians(yaw))) for yaw in range(0, 90, 5))
    return cube - fit(np.full(len(angles), CYLINDER_RADIUS))


@dataclass(frozen=True)
class Detection:
    """One part as seen in one image."""

    color: str
    shape: str
    x: float
    y: float
    on_belt: bool
    score: float  # 0 to 1: how well a whole part of this shape explains what is seen
    sure: bool = True  # False if it touches a part of its color, so its shape is a guess


def detect_parts(image: np.ndarray, camera: Camera) -> list[Detection]:
    """Find the parts on the table and belt in an overhead RGB image."""
    # Smooth out camera noise first: it scatters the hue of gray surfaces.
    hsv = cv2.cvtColor(cv2.GaussianBlur(image, (0, 0), 1.0), cv2.COLOR_RGB2HSV)
    _hide_bins(hsv, camera)
    found = []
    for color, ranges in HUES.items():
        mask = np.zeros(hsv.shape[:2], np.uint8)
        for low, high in ranges:
            mask |= cv2.inRange(hsv, (low, MIN_SATURATION, MIN_VALUE), (high, 255, 255))
        # Close the gaps that scratches and cracks leave.
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        outlines, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        for outline in outlines:
            pieces = _split_touching(outline, camera)
            parts = [p for piece in pieces if (p := _recognize(piece, color, camera))]
            pair = _recognize_pair(pieces, color, camera) if (
                len(pieces) == 2 and len(parts) < 2) else []
            if pieces and not parts:  # one lying on another of its color looks like a tall part
                tall = _recognize(outline[:, 0], color, camera, layers=2)
                if tall and not (pair and pair[0].score > tall.score):
                    parts, pair = [replace(tall, score=min(tall.score, CLEAR_SCORE - 0.01),
                                           sure=False)], []
            found += pair or [replace(p, sure=p.sure and len(pieces) == 1) for p in parts]
    return found


def _color_mask(hsv: np.ndarray, color: str) -> np.ndarray:
    mask = np.zeros(hsv.shape[:2], np.uint8)
    for low, high in HUES[color]:
        mask = cv2.bitwise_or(mask, cv2.inRange(
            hsv, (low, MIN_SATURATION, MIN_VALUE), (high, 255, 255)))  # type: ignore[assignment]
    return mask


def find_on_a_wall(image: np.ndarray, camera: Camera, color: str) -> tuple[float, float] | None:
    """Where a part of this color stands on the wall of a bin, if one does.

    Only to be used for a part that came off the cup: `detect_parts` leaves out the bins, whose
    walls have the same colors as the parts.
    """
    hsv = cv2.cvtColor(cv2.GaussianBlur(image, (0, 0), 1.0), cv2.COLOR_RGB2HSV)
    mask = _color_mask(hsv, color) > 0
    along = np.arange(-BIN_HALF_WIDTH - 0.01, BIN_HALF_WIDTH + 0.011, 0.004)
    across = BIN_HALF_WIDTH + np.arange(-0.018, 0.019, 0.004)
    walls = [(s * a, b) for a in across for b in along for s in (-1, 1)]
    spots = np.array([(b.center[0] + dx, b.center[1] + dy) for b in BINS.values()
                      for u, v in walls for dx, dy in ((u, v), (v, u))])
    angles = np.linspace(0, 2 * np.pi, 16, endpoint=False)
    ring = [(r * np.cos(a), r * np.sin(a), z) for a in angles for r, z in (
        (0.017, BIN_WALL_HEIGHT + 2 * PART_HALF_HEIGHT), (0.009, BIN_WALL_HEIGHT
         + 2 * PART_HALF_HEIGHT), (0.017, BIN_WALL_HEIGHT + 0.008))]
    points = np.concatenate([spots + (x, y) for x, y, _ in ring])
    heights = np.repeat([z for *_, z in ring], len(spots))
    pixels = np.round(camera.to_pixels(np.column_stack([points, heights]))).astype(int)
    pixels = np.clip(pixels, 0, np.array(camera.size) - 1)
    share = mask[pixels[:, 1], pixels[:, 0]].reshape(len(ring), -1).mean(axis=0)
    # The top of a part has one shade. A wall of the same color with a part behind it has several.
    top = np.array([z > BIN_WALL_HEIGHT + PART_HALF_HEIGHT for *_, z in ring])
    shade = hsv[pixels[:, 1], pixels[:, 0], 2].reshape(len(ring), -1)[top].astype(float)
    even = (np.abs(shade - np.median(shade, axis=0)) < 0.08 * np.median(shade, axis=0)).mean(axis=0)
    alike = np.repeat([bin_.rgba == COLORS[color] for bin_ in BINS.values()], len(walls) * 2)
    share = np.where((even > EVEN) | ~alike, share, 0.0)
    if share.max() < ON_A_WALL:
        return None
    best = spots[share.argmax()]
    near = (share > share.max() - 0.02) & (np.linalg.norm(spots - best, axis=1) < 0.02)
    x, y = spots[near].mean(axis=0)
    return float(x), float(y)


def _hide_bins(hsv: np.ndarray, camera: Camera) -> None:
    """Blank out the bins and their labels, which share the parts' colors."""
    x0 = min(b.center[0] for b in BINS.values()) - BIN_HALF_WIDTH - 0.03
    x1 = max(b.center[0] for b in BINS.values()) + BIN_HALF_WIDTH + 0.03
    y0 = min(b.center[1] for b in BINS.values()) - BIN_HALF_WIDTH  # parts can lie right before it
    corners = [(x0, y0, 0), (x1, y0, 0), (x1, 0.75, 0), (x0, 0.75, 0)]
    cv2.fillConvexPoly(hsv, np.round(camera.to_pixels(np.array(corners))).astype(np.int32), 0)


def _surface(camera: Camera, pixel: Numbers) -> tuple[bool, float]:
    """Whether a pixel shows the belt, and the height of the surface there."""
    x, _ = camera.to_plane(pixel, BELT_TOP + PART_HALF_HEIGHT)
    on_belt = abs(x - BELT_X) < BELT_HALF_WIDTH + 0.01
    return on_belt, BELT_TOP if on_belt else 0.0


def _silhouette(shape: str, x: float, y: float, yaw: float, bottom: float, camera: Camera,
                layers: int = 1) -> np.ndarray:
    """The outline that a part would have in the image."""
    if shape == "cube":
        angles, radius = yaw + np.pi / 4 + np.arange(4) * np.pi / 2, CUBE_HALF_WIDTH * np.sqrt(2)
    else:
        angles, radius = np.arange(32) * np.pi / 16, CYLINDER_RADIUS
    ring = np.stack([x + radius * np.cos(angles), y + radius * np.sin(angles)], axis=1)
    corners = [np.column_stack([ring, np.full(len(ring), z)])
               for z in (bottom, bottom + 2 * PART_HALF_HEIGHT * layers)]
    return cv2.convexHull(camera.to_pixels(np.vstack(corners)).astype(np.float32))[:, 0]


def _split_touching(outline: np.ndarray, camera: Camera) -> list[np.ndarray]:
    """Separate parts of one color that touch, judging by the size of the blob."""
    area = cv2.contourArea(outline)
    if area < 200:
        return []  # too small to be a part: a reflection, or a light on the arm
    center = outline[:, 0].mean(axis=0)
    _, bottom = _surface(camera, center)
    x, y = camera.to_plane(center, bottom + PART_HALF_HEIGHT)
    expected = cv2.contourArea(_silhouette("cylinder", x, y, 0, bottom, camera))
    count = int(round(area / expected))
    if count <= 1:
        return [outline[:, 0]]
    left, top, width, height = cv2.boundingRect(outline)
    blob = np.zeros((height, width), np.uint8)
    cv2.drawContours(blob, [outline - [left, top]], -1, 1, cv2.FILLED)
    pixels = np.argwhere(blob)[:, ::-1].astype(np.float32) + [left, top]
    pixels = pixels.astype(np.float32)
    cv2.setRNGSeed(0)
    stop = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 0.1)
    _, labels, _ = cv2.kmeans(pixels, count, None, stop, 5, cv2.KMEANS_PP_CENTERS)
    return [pixels[labels[:, 0] == i] for i in range(count)]


def _recognize(points: np.ndarray, color: str, camera: Camera,
               layers: int = 1) -> Detection | None:
    """Work out which shape, where, best explains a blob.

    With two `layers`, the upper part is reported where it would seem to be if it were lying on
    the surface, as for a part on one of another color. The robot finds out when it gets close.
    """
    hull = cv2.convexHull(points.astype(np.float32))[:, 0]
    origin = np.floor(hull.min(axis=0)) - 12
    size = np.ceil(hull.max(axis=0) - origin).astype(int) + 12
    if (size > 200).any():
        return None
    seen, center = _fill(hull, origin, size)
    on_belt, bottom = _surface(camera, center)
    # Seen from an angle, a part's outline is centered on its middle height.
    middle = bottom + PART_HALF_HEIGHT * layers
    x, y = camera.to_plane(center, middle)
    best: tuple | None = None
    options = [("cylinder", 0.0)] + [("cube", np.radians(a)) for a in range(0, 90, 5)]
    for shape, yaw in options:
        model, model_center = _fill(_silhouette(shape, x, y, yaw, bottom, camera, layers),
                                    origin, size)
        score = (seen & model).sum() / max((seen | model).sum(), 1)
        if best is None or score > best[0]:
            best = (score, shape, model_center)
    assert best is not None  # there is always at least one option
    score, shape, model_center = best
    correction = camera.to_plane(center, middle) - camera.to_plane(model_center, middle)
    x, y = x + correction[0], y + correction[1]
    if layers > 1:
        eye, top = camera.position, bottom + 2 * PART_HALF_HEIGHT
        x, y = eye[:2] + (np.array([x, y]) - eye[:2]) * (eye[2] - top) / (
            eye[2] - top - 2 * PART_HALF_HEIGHT)
    if score < MIN_SCORE or (on_belt and y < VISIBLE_Y):
        return None
    return Detection(color, shape, float(x), float(y), bool(on_belt), float(score))


def _recognize_pair(pieces: list[np.ndarray], color: str, camera: Camera) -> list[Detection]:
    """Find the two parts that together best explain a blob that was not split well."""
    points = np.vstack(pieces)
    origin = np.floor(points.min(axis=0)) - 12
    size = np.ceil(points.max(axis=0) - origin).astype(int) + 12
    if (size > 200).any():
        return []
    seen = np.zeros((size[1], size[0]), bool)
    spots = np.round(points - origin).astype(int)
    seen[spots[:, 1], spots[:, 0]] = True
    options = [("cylinder", 0.0)] + [("cube", np.radians(a)) for a in range(0, 90, 10)]

    def mask(shape: str, yaw: float, x: float, y: float) -> np.ndarray:
        # Half on the belt and half off it, a part lies at a height in between.
        beyond = abs(x - BELT_X) - BELT_HALF_WIDTH
        bottom = 0.0 if beyond > CUBE_HALF_WIDTH else BELT_TOP
        return _fill(_silhouette(shape, x, y, yaw, bottom, camera), origin, size)[0]

    def fit(one: np.ndarray, other: np.ndarray) -> float:
        both = one | other
        return (seen & both).sum() / max((seen | both).sum(), 1)

    guesses = []
    for piece in pieces:
        center = piece.mean(axis=0)
        _, bottom = _surface(camera, center)
        x, y = camera.to_plane(center, bottom + PART_HALF_HEIGHT)
        guesses.append(("cylinder", 0.0, float(x), float(y)))
    masks = [mask(*g) for g in guesses]
    best = fit(*masks)
    for step in (0.008, 0.004, 0.002, 0.002):
        for i in (0, 1):
            shape, yaw, x, y = guesses[i]
            tries = [(shape, yaw, x + dx * step, y + dy * step)
                     for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
            for _ in range(2):  # first where it is, and then which shape it has
                for option in tries:
                    drawn = mask(*option)
                    score = fit(drawn, masks[1 - i])
                    if score > best + 1e-6:
                        best, guesses[i], masks[i] = score, option, drawn
                tries = [(*kind, *guesses[i][2:]) for kind in options]
    apart = np.hypot(guesses[0][2] - guesses[1][2], guesses[0][3] - guesses[1][3])
    if best < PAIR_SCORE or apart < 1.8 * CYLINDER_RADIUS:
        return []
    found = [Detection(color, shape, x, y, abs(x - BELT_X) < BELT_HALF_WIDTH + 0.01, float(best),
                       sure=False) for shape, _, x, y in guesses]
    return [d for d in found if not (d.on_belt and d.y < VISIBLE_Y)]


def _fill(polygon: np.ndarray, origin: np.ndarray, size: tuple[int, int]) -> tuple[np.ndarray,
          np.ndarray]:
    """A filled polygon as a mask, and its centroid in image pixels."""
    mask = np.zeros((size[1], size[0]), np.uint8)
    shift = 4  # draw with 1/16 pixel precision
    cv2.fillConvexPoly(mask, np.round((polygon - origin) * 2**shift).astype(np.int32), 1,
                       shift=shift)
    moments = cv2.moments(polygon.astype(np.float32).reshape(-1, 1, 2) - origin.astype(np.float32))
    area = max(moments["m00"], 1e-6)
    return mask.astype(bool), origin + [moments["m10"] / area, moments["m01"] / area]


# --- tracking -------------------------------------------------------------------------


@dataclass(frozen=True)
class SeenPart:
    """What the robot believes about one part."""

    id: str
    color: str
    shape: str
    x: float  # position at `seen_at`
    y: float
    on_belt: bool
    speed: float  # along the belt, m/s
    seen_at: float  # simulated time of the last sighting
    sure: bool = True  # whether its shape was ever seen without another part touching it
    raised: float = 0.0  # the height of the bin's wall that it stands on
    seen_close: bool = False  # its shape was corrected by the wrist camera, which sees it best

    def position_at(self, time: float) -> tuple[float, float]:
        """Where the part should be at a time, if it keeps moving with the belt."""
        y = self.y + self.speed * (time - self.seen_at)
        return self.x, min(y, max(self.y, BELT_END)) if self.speed else self.y


class Tracker:
    """Keeps an id for each part over time, and measures how fast parts move."""

    FORGET_AFTER = 3  # looks in which a part should have been visible but was not
    DOUBT = 0.045  # meters: less than this between two ways to tell parts apart is not enough
    NUDGE = 0.16  # how far from its place a lost part is still taken for the same one

    def __init__(self) -> None:
        self.parts: dict[str, SeenPart] = {}
        # Parts that were lost and found again. They may have been mixed up with a similar part,
        # so what was known about them, such as damage, has to be checked again.
        self.refound: set[str] = set()
        self.certain: set[str] = set()  # those of them that cannot be another part
        self._lost: dict[str, tuple[SeenPart, float]] = {}  # and how far away each may be
        self._missed: dict[str, int] = {}
        self._next = 1

    def update(self, frames: list[tuple[float, list[Detection]]],
               hidden: Callable[[float, float], bool] = lambda x, y: False) -> None:
        """Take in the detections of a short burst of frames, as (time, detections).

        `hidden(x, y)` tells whether the arm blocks the view of a point.
        """
        time = frames[-1][0]
        sightings = _link(frames, hidden)
        matched = _assign(sightings, list(self.parts.values()), lambda s, p: _same(s, p, time))
        self._doubt_swaps(sightings, matched, time)
        # What is left may be parts that were pushed or dropped.
        rest = [i for i in range(len(sightings)) if i not in matched]
        missing = {p.id: (p, self.NUDGE) for p in self.parts.values()
                   if p.id not in matched.values()
                   # One that lay on the table and is hidden now may have rolled into view. No
                   # new parts appear there.
                   and not (p.on_belt and not _at_the_edge(p) and hidden(*p.position_at(time)))}
        missing |= self._lost
        found = _assign([sightings[i] for i in rest], [p for p, _ in missing.values()],
                        lambda s, p: _pushed(s, p, missing[p.id][1]))
        found_again = {part_id: missing[part_id][0] for part_id in found.values()}
        for place, part_id in found.items():
            matched[rest[place]] = part_id
            self.refound.add(part_id)
            # It came off the cup. New parts appear only on the belt, so if nothing else of its
            # color turned up on the table, or is missing and could be here, it is the same one.
            color = missing[part_id][0].color
            if (part_id in self._lost and missing[part_id][1] == np.inf
                    and not sightings[rest[place]].on_belt
                    and sum(_pushed(sightings[rest[place]], p, within) is not None
                            for p, within in missing.values()) == 1
                    and sum(sightings[i].color == color and not sightings[i].on_belt
                            for i in rest) == 1):
                self.certain.add(part_id)
            self._lost.pop(part_id, None)
        for i, sighting in enumerate(sightings):
            if i not in matched:
                matched[i] = f"p{self._next}"
                self._next += 1
            tracked = self.parts.get(matched[i])
            before = tracked or found_again.get(matched[i])
            if tracked and tracked.seen_close:
                sighting = replace(sighting, shape=tracked.shape, sure=True, seen_close=True)
            elif before and before.sure and not sighting.sure:
                sighting = replace(sighting, shape=before.shape, sure=True)
            self.parts[matched[i]] = replace(sighting, id=matched[i])
            self._missed[matched[i]] = 0
        for part_id in list(self.parts):
            if part_id in matched.values():
                continue
            if not hidden(*self.parts[part_id].position_at(time)):
                self._missed[part_id] += 1
                if self._missed[part_id] >= self.FORGET_AFTER:
                    self.lose(self.parts[part_id])

    def _doubt_swaps(self, sightings: list[SeenPart], matched: dict[int, str], time: float) -> None:
        """Two parts of one color that bumped into each other at the end of the belt can have
        changed places. If the other way round fits about as well, check both of them again."""
        for (i, one), (j, other) in combinations(matched.items(), 2):
            fits = [_same(sightings[a], self.parts[b], time)
                    for a, b in ((i, one), (j, other), (i, other), (j, one))]
            ways = [f for f in fits if f is not None]
            if len(ways) == 4 and ways[2] + ways[3] < ways[0] + ways[1] + self.DOUBT ** 2:
                self.refound |= {one, other}
                self.certain -= {one, other}

    def off_the_cup(self) -> list[SeenPart]:
        """Parts that came off the cup and have not been found again."""
        return [part for part, within in self._lost.values() if within == np.inf]

    def on_a_wall(self, part: SeenPart, x: float, y: float, height: float, time: float) -> None:
        """A part that came off the cup stands on the wall of a bin."""
        del self._lost[part.id]
        self._missed[part.id] = 0
        self.parts[part.id] = replace(part, x=x, y=y, on_belt=False, speed=0.0, seen_at=time,
                                      raised=height)

    def recheck_walls(self) -> None:
        """A part on a bin's wall can fall off at any time, so it has to be found anew."""
        for part in [p for p in self.parts.values() if p.raised]:
            self.lose(replace(part, raised=0.0), within=np.inf)

    def fell_into_a_bin(self) -> str | None:
        """A bin has one part more than was put there: the one that came off the cup last."""
        off_the_cup = [i for i, (_, within) in self._lost.items() if within == np.inf]
        if not off_the_cup:
            return None
        del self._lost[off_the_cup[-1]]
        return off_the_cup[-1]

    def forget(self, part_id: str) -> None:
        """Stop tracking a part, because it was picked up."""
        self.parts.pop(part_id, None)
        self._missed.pop(part_id, None)
        self.refound.discard(part_id)
        self.certain.discard(part_id)

    def correct_shape(self, part: SeenPart) -> None:
        """Seen from close by, a part has the other shape. It may also be another part, so what
        was known about it has to be checked again."""
        other = "cylinder" if part.shape == "cube" else "cube"
        self.parts[part.id] = replace(part, shape=other, sure=True, seen_close=True)
        self.refound.add(part.id)
        self.certain.discard(part.id)

    def lose(self, part: SeenPart, within: float = NUDGE) -> None:
        """A part is not where it should be. It keeps its id if it turns up again."""
        self.forget(part.id)
        self._lost[part.id] = (part, within)


def _same(sighting: SeenPart, part: SeenPart, time: float) -> float | None:
    """How well a sighting fits a part that is where it should be: lower is better."""
    if (part.color, part.on_belt) != (sighting.color, sighting.on_belt):
        return None
    x, y = part.position_at(sighting.seen_at)
    distance = np.hypot(sighting.x - x, sighting.y - y)
    # A belt part's position is less certain the longer it was not seen.
    allowed = 0.03 + (0.1 * part.speed * (time - part.seen_at) if part.speed else 0)
    beside = abs(sighting.x - x) < 0.05
    # Behind a queue, it stops before the end of the belt.
    queued = (part.speed and not sighting.speed and y > BELT_END - 0.05
              and beside and y - 0.14 < sighting.y < y + 0.02)
    # When a part is taken from the queue, those behind it move up.
    moved_up = part.on_belt and not part.speed and beside and y - 0.02 < sighting.y < y + 0.14
    if not (distance < allowed or queued or moved_up or _rode_on(sighting, part)):
        return None
    # Squares, so that two parts that both moved up a little beat one that moved up a lot:
    # parts in a queue keep their order.
    return float(distance ** 2 + (0.03 ** 2 if sighting.shape != part.shape else 0))


def _rode_on(sighting: SeenPart, part: SeenPart) -> bool:
    """Whether the belt changed speed since: then the part is somewhere between where the old and
    the new speed would have taken it."""
    ridden = sorted(part.y + v * (sighting.seen_at - part.seen_at)
                    for v in (part.speed, sighting.speed))
    return bool(part.speed and sighting.speed and abs(sighting.x - part.x) < 0.05
                and ridden[0] - 0.02 < sighting.y < ridden[1] + 0.02)


def _pushed(sighting: SeenPart, part: SeenPart, within: float) -> float | None:
    """How well a sighting fits a part that was pushed, dropped or lost from view."""
    if sighting.color != part.color:
        return None
    distance = float(np.hypot(sighting.x - part.x, sighting.y - part.position_at(
        sighting.seen_at)[1]))
    if within == np.inf:  # it came off the cup at (x, y), and can have rolled anywhere
        if sighting.speed < 0.01:
            return distance
        # If it fell onto the belt, it rides on from there, as far as the belt goes. It can have
        # flown a little to the side first. Otherwise this is a new part.
        ridden = min(part.y + sighting.speed * (sighting.seen_at - part.seen_at), BELT_END)
        beside = abs(sighting.x - part.x) < 0.15 and (
            abs(sighting.y - ridden) < 0.12
            # At the end of the belt it is stopping, so it rode faster than it moves now.
            or ridden < sighting.y and sighting.y > BELT_END - 0.05)
        return float(np.hypot(sighting.x - part.x, sighting.y - ridden)) if beside else None
    if sighting.shape != part.shape and sighting.sure and part.sure:
        distance += 0.03
    if sighting.on_belt and _at_the_edge(part) and distance >= within:  # the belt took it along
        return distance if sighting.y > part.y and sighting.speed < 0.01 else None
    if _rode_on(sighting, part):
        return min(distance, within)
    return distance if distance < within and (
        sighting.on_belt == part.on_belt or _at_the_edge(part)) else None


def _at_the_edge(part: SeenPart) -> bool:
    """Whether a part lies against the side of the belt, so that it may be on it or not."""
    return BELT_HALF_WIDTH - 0.005 < abs(part.x - BELT_X) < BELT_HALF_WIDTH + 0.05


def _assign(sightings: list[SeenPart], parts: list[SeenPart],
            misfit: Callable[[SeenPart, SeenPart], float | None]) -> dict[int, str]:
    """Pair sightings with parts: as many as possible, and then the best total fit."""
    best: dict[int, tuple[int, float, dict[int, str]]] = {0: (0, 0.0, {})}  # by parts used
    for i, sighting in enumerate(sightings):
        fits = [(j, m) for j, p in enumerate(parts) if (m := misfit(sighting, p)) is not None]
        for used, (count, total, pairs) in list(best.items()):
            for j, m in fits:
                if used & 1 << j:
                    continue
                option = (count + 1, total + m, {**pairs, i: parts[j].id})
                old = best.get(used | 1 << j)
                if old is None or (-option[0], option[1]) < (-old[0], old[1]):
                    best[used | 1 << j] = option
    return min(best.values(), key=lambda b: (-b[0], b[1]))[2]


def _link(frames: list[tuple[float, list[Detection]]],
          hidden: Callable[[float, float], bool]) -> list[SeenPart]:
    """Follow each part through a burst of frames; fit its position and speed."""
    chains: list[list[tuple[float, Detection]]] = []
    for time, detections in frames:
        free = [c for c in chains]
        for detection in detections:
            near = [c for c in free if c[-1][1].color == detection.color
                    and c[-1][1].on_belt == detection.on_belt
                    and np.hypot(c[-1][1].x - detection.x, c[-1][1].y - detection.y) < 0.035]
            if near:
                chain = min(near, key=lambda c: np.hypot(c[-1][1].x - detection.x,
                                                         c[-1][1].y - detection.y))
                free.remove(chain)
                chain.append((time, detection))
            else:
                chains.append([(time, detection)])
    seen = []
    last = frames[-1][0]
    for chain in chains:
        # Seen only once or twice in a burst: half hidden, or just appearing.
        if len(chain) < min(3, len(frames)) or chain[-1][0] != last:
            continue
        # Something partly covering a part shifts where it seems to be: such views match the
        # expected outline less well than the others.
        best = max(d.score for _, d in chain)
        clear = [(t, d) for t, d in chain if d.score > best - 0.03]
        moved = chain[-1][1].y - chain[0][1].y > 0.005
        if moved and (best < CLEAR_SCORE or len(clear) < min(3, len(frames))):
            if hidden(chain[-1][1].x, chain[-1][1].y):
                continue  # the arm covers some of it, so its speed would be wrong
            clear = chain  # in plain view: a rough match is better than missing a part
        chain = clear
        times = np.array([t for t, _ in chain]) - last
        xs, ys = np.array([(d.x, d.y) for _, d in chain]).T
        on_belt, speed, y = chain[-1][1].on_belt, 0.0, float(ys.mean())
        if on_belt and len(chain) >= 3:
            speed, y = (float(v) for v in np.polyfit(times, ys, 1))
            if speed < 0.005:  # resting at the end of the belt
                speed, y = 0.0, float(ys.mean())
        shapes = [d.shape for _, d in chain]
        seen.append(SeenPart("", chain[-1][1].color, max(set(shapes), key=shapes.count),
                             float(xs.mean()), y, on_belt, speed, last,
                             all(d.sure for _, d in chain)))
    return seen
