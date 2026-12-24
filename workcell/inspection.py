"""Checking close-ups from the wrist camera for damage, without AI (TASKS.md 2.2).

An inspector is any function that turns a close-up into a `Verdict`. `check_close_up` is the
simple one; the AI one is in ai.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from workcell.layout import (
    CUBE_HALF_WIDTH,
    CYLINDER_RADIUS,
    Numbers,
)
from workcell.perception import HUES, MIN_SATURATION, MIN_VALUE, Camera

CLOSE_UP_SIZE = (960, 960)  # the wrist camera's image
CROP_PIXELS = 384
CROP_WIDTH = 0.064  # meters across at the height of the part's top
EDGE_MARGIN = 0.002  # meters along the edge of the top face that are not checked


@dataclass(frozen=True)
class Verdict:
    """What an inspection found on one part."""

    defect: bool
    type: str  # "scratch", "chip", "crack" or "none"
    confidence: float  # 0 to 1
    reason: str


class InspectionError(Exception):
    """An inspector could not give a verdict."""


Inspector = Callable[[np.ndarray], Verdict]


def shows_part(close_up: np.ndarray, color: str) -> bool:
    """Whether a part of this color is really in the middle of a close-up.

    Looks at most of the top face, so that a label on it does not hide the color.
    """
    middle = slice(CROP_PIXELS // 2 - 90, CROP_PIXELS // 2 + 90)
    hsv = cv2.cvtColor(close_up[middle, middle], cv2.COLOR_RGB2HSV)
    seen = sum(cv2.inRange(hsv, (low, MIN_SATURATION, MIN_VALUE), (high, 255, 255)).mean() / 255
               for low, high in HUES[color])
    return bool(seen > 0.5)


def color_share(image: np.ndarray, outline: np.ndarray, color: str) -> float:
    """How much of an outline, in pixels, has this color.

    Only the outline counts, because a label can cover the middle of a part.
    """
    mask = np.zeros(image.shape[:2], np.uint8)
    cv2.polylines(mask, [np.round(outline).astype(np.int32)], True, 255, thickness=3)
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)[mask > 0]
    hue, colored = hsv[:, 0], (hsv[:, 1] >= MIN_SATURATION) & (hsv[:, 2] >= MIN_VALUE)
    right = np.any([(low <= hue) & (hue <= high) for low, high in HUES[color]], axis=0)
    return float(np.mean(right & colored))


def crop_close_up(image: np.ndarray, camera: Camera, top_center: Numbers) -> np.ndarray:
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
    sunny = _in_the_sun(smooth, np.median(smooth[face], axis=0), strongest, weak)
    if sunny.any():
        # Where sunny paint blends into something darker it is less bright, but still pale. In a
        # mark, the weak colors are stronger than in the sunny paint around it.
        near = cv2.dilate(sunny.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool)
        sunny |= near & (smooth <= np.median(smooth[sunny], axis=0) + 2).all(axis=2)
    paler = paleness > np.median(paleness[face]) + 0.09
    pale = face & paler & ~sunny & ~_beside(
        face, vivid & paler & (smooth.argmax(axis=2) == strongest))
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


def _in_the_sun(image: np.ndarray, paint: np.ndarray, strongest: int, weak: list[int],
                ) -> np.ndarray:
    """Where the paint is only lit more than most of the face, beside the arm's shadow.

    There the strongest color can be brighter than an image can show, so the paint seems pale.
    The other two still get brighter by the same factor, unlike in a mark.
    """
    if paint[strongest] > 220:  # most of the face is in the sun itself
        return np.zeros(image.shape[:2], bool)
    more = image[..., weak] / np.maximum(paint[weak], 1)
    even = more.max(axis=2) < 1.15 * more.min(axis=2)
    lit = (more.max(axis=2) < MOST_LIGHT) & (more.min(axis=2) * paint[strongest] > 240)
    return (image[..., strongest] > 240) & even & lit


def _beside(face: np.ndarray, paler: np.ndarray) -> np.ndarray:
    """Paint of a touching part in a lighter shade of the same color, with a little around it.

    It reaches into the face from outside. Marks lie on the face.
    """
    _, labels, stats, _ = cv2.connectedComponentsWithStats(paler.astype(np.uint8))
    inside = np.bincount(labels[face], minlength=len(stats))
    outside = stats[:, cv2.CC_STAT_AREA] - inside > inside
    outside[0] = False  # what is not paler
    others = np.isin(labels, np.flatnonzero(outside)).astype(np.uint8)
    return cv2.dilate(others, np.ones((7, 7), np.uint8)).astype(bool)


MOST_LIGHT = 2.5  # how many times brighter the paint is in the sun than in the shade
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

    def distance(shape: str, yaw: float, row: Any,
                 column: Any) -> Any:  # from the center, as a fraction of the shape
        if shape == "cylinder":
            return np.hypot(row, column) / CYLINDER_RADIUS
        u = column * np.cos(yaw) + row * np.sin(yaw)
        v = row * np.cos(yaw) - column * np.sin(yaw)
        return np.maximum(np.abs(u), np.abs(v)) / CUBE_HALF_WIDTH

    best: tuple | None = None
    reach = 24  # pixels of shift that are tried: 16 mm
    framed = cv2.copyMakeBorder(painted, reach, reach, reach, reach, cv2.BORDER_REPLICATE)
    for shape, yaw in [("cylinder", 0.0)] + [("cube", np.radians(a)) for a in range(0, 90, 3)]:
        away = distance(shape, yaw, row * unit, column * unit)
        inner, ring = away < 1.0, (away >= 1.0) & (away < 1.12)
        template = (inner / inner.sum() - 0.5 * ring / ring.sum()).astype(np.float32)
        fit = cv2.matchTemplate(framed, template, cv2.TM_CCORR)
        _, score, _, (x, y) = cv2.minMaxLoc(fit)
        if best is None or score > best[0]:
            best = (score, shape, yaw, (y - reach) * unit, (x - reach) * unit)
    assert best is not None  # there is always at least one option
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
