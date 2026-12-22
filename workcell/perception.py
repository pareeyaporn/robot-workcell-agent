"""Part detection and defect inspection from camera images only (TASKS.md 2.1, 2.2).

Finds parts in the overhead image, tracks them over time, and checks close-ups from the
wrist camera for damage. The inputs are
the image, the camera's calibration, the fixed layout of the cell, the known sizes of the
parts, and the robot's own joint angles. Never true part positions.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import cv2
import numpy as np

from workcell.scene import (
    BELT_HALF_WIDTH, BELT_TOP, BELT_X, BELT_Y, BIN_HALF_WIDTH, BINS, CUBE_HALF_WIDTH,
    CYLINDER_RADIUS, FEEDER_Y, PART_HALF_HEIGHT,
)

IMAGE_SIZE = (1280, 960)  # width, height
# Hue ranges on OpenCV's 0-180 scale.
HUES = {"red": ((0, 12), (168, 180)), "green": ((45, 88),), "blue": ((104, 130),)}
MIN_SATURATION = 90
MIN_VALUE = 30
CLEAR_SCORE = 0.90  # below this in every view, the arm may be covering some of the part
MIN_SCORE = 0.80  # overlap between what is seen and what a whole part would look like
VISIBLE_Y = FEEDER_Y[1] + 0.025  # parts are fully out of the feeder from here
BELT_END = BELT_Y[1] - 0.02  # the center of a part resting against the stop


class Camera:
    """Converts between pixels and positions in the cell."""

    def __init__(self, position, rotation, fovy: float, size: tuple[int, int] = IMAGE_SIZE):
        self.position = np.asarray(position)
        self._rotation = np.asarray(rotation)  # columns: right, up, backward
        self.size = size
        self._focal = size[1] / 2 / np.tan(fovy / 2)

    def to_pixels(self, points: np.ndarray) -> np.ndarray:
        local = (np.atleast_2d(points) - self.position) @ self._rotation
        scale = self._focal / -local[:, 2]
        return np.stack([self.size[0] / 2 + local[:, 0] * scale - 0.5,
                         self.size[1] / 2 - local[:, 1] * scale - 0.5], axis=1)

    def to_plane(self, pixel, height: float) -> np.ndarray:
        """The (x, y) where the line of sight through a pixel crosses a height."""
        local = np.array([(pixel[0] + 0.5 - self.size[0] / 2) / self._focal,
                          -(pixel[1] + 0.5 - self.size[1] / 2) / self._focal, -1.0])
        ray = self._rotation @ local
        return (self.position + ray * (height - self.position[2]) / ray[2])[:2]


@dataclass(frozen=True)
class Detection:
    color: str
    shape: str
    x: float
    y: float
    on_belt: bool
    score: float  # 0 to 1: how well a whole part of this shape explains what is seen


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
            for piece in _split_touching(outline, camera):
                detection = _recognize(piece, color, camera)
                if detection is not None:
                    found.append(detection)
    return found


def _hide_bins(hsv: np.ndarray, camera: Camera) -> None:
    """Blank out the bins and their labels, which share the parts' colors."""
    x0 = min(b.center[0] for b in BINS.values()) - BIN_HALF_WIDTH - 0.03
    x1 = max(b.center[0] for b in BINS.values()) + BIN_HALF_WIDTH + 0.03
    y0 = min(b.center[1] for b in BINS.values()) - BIN_HALF_WIDTH - 0.03
    corners = [(x0, y0, 0), (x1, y0, 0), (x1, 0.75, 0), (x0, 0.75, 0)]
    cv2.fillConvexPoly(hsv, np.round(camera.to_pixels(np.array(corners))).astype(np.int32), 0)


def _surface(camera: Camera, pixel) -> tuple[bool, float]:
    """Whether a pixel shows the belt, and the height of the surface there."""
    x, _ = camera.to_plane(pixel, BELT_TOP + PART_HALF_HEIGHT)
    on_belt = abs(x - BELT_X) < BELT_HALF_WIDTH + 0.01
    return on_belt, BELT_TOP if on_belt else 0.0


def _silhouette(shape: str, x, y, yaw, bottom: float, camera: Camera) -> np.ndarray:
    """The outline that a part would have in the image."""
    if shape == "cube":
        angles, radius = yaw + np.pi / 4 + np.arange(4) * np.pi / 2, CUBE_HALF_WIDTH * np.sqrt(2)
    else:
        angles, radius = np.arange(32) * np.pi / 16, CYLINDER_RADIUS
    ring = np.stack([x + radius * np.cos(angles), y + radius * np.sin(angles)], axis=1)
    corners = [np.column_stack([ring, np.full(len(ring), z)])
               for z in (bottom, bottom + 2 * PART_HALF_HEIGHT)]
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


def _recognize(points: np.ndarray, color: str, camera: Camera) -> Detection | None:
    """Work out which shape, where, best explains a blob."""
    hull = cv2.convexHull(points.astype(np.float32))[:, 0]
    origin = np.floor(hull.min(axis=0)) - 12
    size = np.ceil(hull.max(axis=0) - origin).astype(int) + 12
    if (size > 200).any():
        return None
    seen, center = _fill(hull, origin, size)
    on_belt, bottom = _surface(camera, center)
    # Seen from an angle, a part's outline is centered on its middle height.
    middle = bottom + PART_HALF_HEIGHT
    x, y = camera.to_plane(center, middle)
    best = None
    options = [("cylinder", 0.0)] + [("cube", np.radians(a)) for a in range(0, 90, 5)]
    for shape, yaw in options:
        model, model_center = _fill(_silhouette(shape, x, y, yaw, bottom, camera), origin, size)
        score = (seen & model).sum() / max((seen | model).sum(), 1)
        if best is None or score > best[0]:
            best = (score, shape, model_center)
    score, shape, model_center = best
    correction = camera.to_plane(center, middle) - camera.to_plane(model_center, middle)
    x, y = x + correction[0], y + correction[1]
    if score < MIN_SCORE or (on_belt and y < VISIBLE_Y):
        return None
    return Detection(color, shape, float(x), float(y), bool(on_belt), float(score))


def _fill(polygon, origin, size) -> tuple[np.ndarray, np.ndarray]:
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

    def position_at(self, time: float) -> tuple[float, float]:
        y = self.y + self.speed * (time - self.seen_at)
        return self.x, min(y, max(self.y, BELT_END)) if self.speed else self.y


class Tracker:
    """Keeps an id for each part over time, and measures how fast parts move."""

    FORGET_AFTER = 3  # looks in which a part should have been visible but was not

    def __init__(self):
        self.parts: dict[str, SeenPart] = {}
        self._missed: dict[str, int] = {}
        self._next = 1

    def update(self, frames: list[tuple[float, list[Detection]]], hidden=lambda x, y: False):
        """Take in the detections of a short burst of frames, as (time, detections).

        `hidden(x, y)` tells whether the arm blocks the view of a point.
        """
        time = frames[-1][0]
        sightings = _link(frames, hidden)
        pairs = []
        for i, sighting in enumerate(sightings):
            for part in self.parts.values():
                if (part.color, part.on_belt) != (sighting.color, sighting.on_belt):
                    continue
                x, y = part.position_at(sighting.seen_at)
                distance = np.hypot(sighting.x - x, sighting.y - y)
                # A belt part's position is less certain the longer it was not seen.
                allowed = 0.03 + (0.1 * part.speed * (time - part.seen_at) if part.speed else 0)
                # Behind a queue, it stops before the end of the belt.
                queued = (part.speed and not sighting.speed and y > BELT_END - 0.05
                          and abs(sighting.x - x) < 0.05 and y - 0.14 < sighting.y < y + 0.02)
                if distance < allowed or queued:
                    pairs.append((distance, i, part.id))
        matched: dict[int, str] = {}
        for _, i, part_id in sorted(pairs):
            if i not in matched and part_id not in matched.values():
                matched[i] = part_id
        for i, sighting in enumerate(sightings):
            part_id = matched.get(i)
            if part_id is None:
                part_id = f"p{self._next}"
                self._next += 1
            self.parts[part_id] = replace(sighting, id=part_id)
            self._missed[part_id] = 0
        for part_id in list(self.parts):
            if part_id in matched.values() or self.parts[part_id].seen_at == time:
                continue
            if not hidden(*self.parts[part_id].position_at(time)):
                self._missed[part_id] += 1
                if self._missed[part_id] >= self.FORGET_AFTER:
                    self.forget(part_id)

    def forget(self, part_id: str) -> None:
        """Stop tracking a part, for example because it was picked up."""
        self.parts.pop(part_id, None)
        self._missed.pop(part_id, None)


def _link(frames, hidden) -> list[SeenPart]:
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
                             float(xs.mean()), y, on_belt, speed, last))
    return seen


# --- inspection -----------------------------------------------------------------------

CLOSE_UP_SIZE = (960, 960)  # the wrist camera's image
CROP_PIXELS = 384
CROP_WIDTH = 0.064  # meters across at the height of the part's top
EDGE_MARGIN = 0.002  # meters along the edge of the top face that are not checked


@dataclass(frozen=True)
class Verdict:
    defect: bool
    type: str  # "scratch", "chip", "crack" or "none"
    confidence: float  # 0 to 1
    reason: str


class InspectionError(Exception):
    """An inspector could not give a verdict."""


def shows_part(close_up: np.ndarray, color: str) -> bool:
    """Whether a part of this color is really in the middle of a close-up."""
    middle = slice(CROP_PIXELS // 2 - 50, CROP_PIXELS // 2 + 50)
    hsv = cv2.cvtColor(close_up[middle, middle], cv2.COLOR_RGB2HSV)
    seen = sum(cv2.inRange(hsv, (low, MIN_SATURATION, MIN_VALUE), (high, 255, 255)).mean() / 255
               for low, high in HUES[color])
    return seen > 0.5


def crop_close_up(image: np.ndarray, camera: Camera, top_center) -> np.ndarray:
    """Cut out one part, so that its top face is always centered and equally large."""
    x, y, z = top_center
    half = CROP_WIDTH / 2
    across = camera.to_pixels(np.array([(x - half, y, z), (x + half, y, z)]))
    width = np.linalg.norm(across[1] - across[0])
    center = camera.to_pixels(np.array([(x, y, z)]))[0]
    scale = CROP_PIXELS / width
    shift = CROP_PIXELS / 2 - scale * center
    return cv2.warpAffine(image, np.array([[scale, 0, shift[0]], [0, scale, shift[1]]]),
                          (CROP_PIXELS, CROP_PIXELS), flags=cv2.INTER_AREA)


def check_close_up(image: np.ndarray) -> Verdict:
    """Look for marks on the top face, without AI.

    Good parts are painted evenly, so anything that differs from the paint is a mark. Pale
    marks change its color: they are scratches (thin) or chips (compact). Cracks are long,
    thin and dark. The arm's shadow is neither: it is wide, and keeps the paint's color.
    """
    pixels_per_mm = CROP_PIXELS / (CROP_WIDTH * 1000)
    smooth = cv2.GaussianBlur(image, (0, 0), 1.0).astype(np.float32)
    face = _top_face(smooth)
    strongest = int(np.median(smooth[face], axis=0).argmax())
    weak = [c for c in range(3) if c != strongest]
    # Parts that lean against this one can reach into the picture: strong, other colors.
    vivid = smooth.min(axis=2) < 0.45 * smooth.max(axis=2)
    other = (face & vivid & (smooth.argmax(axis=2) != strongest)).astype(np.uint8)
    face &= ~cv2.dilate(other, np.ones((13, 13), np.uint8)).astype(bool)

    # Filling in thin dark lines changes cracks, but not the edge of a shadow.
    inside = np.where(face[..., None], smooth, 0)
    filled = cv2.morphologyEx(inside, cv2.MORPH_CLOSE,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)))
    # Darker than the paint around it as well, unlike the gaps between pale scratches.
    around = cv2.medianBlur(inside.astype(np.uint8), 61)
    darker = face & (inside < 0.92 * filled).all(axis=2) & (inside < 0.92 * around).all(axis=2)
    crack = _large_pieces(darker, 40, MIN_CRACK_MM * pixels_per_mm)

    paleness = smooth[..., weak].min(axis=2) / np.maximum(smooth[..., strongest], 1)
    pale = face & (paleness > np.median(paleness[face]) + 0.09)
    pale &= ~cv2.dilate(crack.astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool)
    pale = _large_pieces(pale)

    pale_mm2, dark_mm2 = pale.sum() / pixels_per_mm**2, crack.sum() / pixels_per_mm**2
    area = max(pale_mm2, dark_mm2)
    if area < MIN_MARK_MM2:
        return Verdict(False, "none", _confidence(MIN_MARK_MM2 / max(area, 0.1)),
                       "the paint is even")
    confidence = _confidence(area / MIN_MARK_MM2)
    if dark_mm2 > pale_mm2:
        return Verdict(True, "crack", confidence, f"dark thin marks, {dark_mm2:.0f} mm2")
    compact = cv2.erode(pale.astype(np.uint8), np.ones((13, 13), np.uint8)).any()
    return Verdict(True, "chip" if compact else "scratch", confidence,
                   f"pale marks, {pale_mm2:.0f} mm2")


MIN_MARK_MM2 = 3.0
MIN_CRACK_MM = 8.0  # the jagged edge of a shadow leaves shorter marks than this


def _top_face(image: np.ndarray) -> np.ndarray:
    """The part's top face as a mask, a little smaller than it is: a square or a circle.

    Finds the shape, angle and small shift that best separate paint from surroundings, as
    parts in a pile can be a few millimeters from where they were thought to be.
    """
    shrink = 4
    small = cv2.resize(image, None, fx=1 / shrink, fy=1 / shrink, interpolation=cv2.INTER_AREA)
    size = len(small)
    row, column = np.mgrid[:size, :size] - (size - 1) / 2
    unit = CROP_WIDTH / size  # meters per pixel
    hues = small / np.maximum(np.linalg.norm(small, axis=2, keepdims=True), 1)
    paint = np.median(hues[np.hypot(row, column) * unit < 0.010], axis=0)
    painted = (hues @ (paint / np.linalg.norm(paint)) > 0.97).astype(np.float32)

    def distance(shape, yaw, row, column):  # from the center, as a fraction of the shape
        if shape == "cylinder":
            return np.hypot(row, column) / CYLINDER_RADIUS
        u = column * np.cos(yaw) + row * np.sin(yaw)
        v = row * np.cos(yaw) - column * np.sin(yaw)
        return np.maximum(np.abs(u), np.abs(v)) / CUBE_HALF_WIDTH

    best = None
    reach = 24  # pixels of shift that are tried: 16 mm
    for shape, yaw in [("cylinder", 0.0)] + [("cube", np.radians(a)) for a in range(0, 90, 3)]:
        away = distance(shape, yaw, row * unit, column * unit)
        inner, ring = away < 1.0, (away >= 1.0) & (away < 1.12)
        template = (inner / inner.sum() - 0.5 * ring / ring.sum()).astype(np.float32)
        fit = cv2.matchTemplate(cv2.copyMakeBorder(painted, *[reach] * 4, cv2.BORDER_REPLICATE),
                                template, cv2.TM_CCORR)
        _, score, _, (x, y) = cv2.minMaxLoc(fit)
        if best is None or score > best[0]:
            best = (score, shape, yaw, (y - reach) * unit, (x - reach) * unit)
    _, shape, yaw, down, right = best
    size = len(image)
    row, column = (np.mgrid[:size, :size] - (size - 1) / 2) * CROP_WIDTH / size
    edge = EDGE_MARGIN / (CYLINDER_RADIUS if shape == "cylinder" else CUBE_HALF_WIDTH)
    return distance(shape, yaw, row - down, column - right) < 1 - edge


def _confidence(margin: float) -> float:
    """From 0.5 at the threshold to nearly 1 far from it."""
    return round(float(1 - 0.5 / max(margin, 1.0)), 2)


def _large_pieces(mask: np.ndarray, area: int = 40, length: float = 0.0) -> np.ndarray:
    """Keep only the pieces of a mask that are big enough, and long enough."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    keep = [i for i in range(1, count) if stats[i, cv2.CC_STAT_AREA] >= area and np.hypot(
        stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]) >= length]
    return np.isin(labels, keep)
