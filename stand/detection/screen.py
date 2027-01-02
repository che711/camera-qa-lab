"""Where the screen of the TestCard is in the frame of the camera, and whether it has moved.

    python -m stand.detection.screen                # where the screen is now
    python -m stand.detection.screen --seconds 600  # and how far it moves in ten minutes

The TestCard shows four AprilTags, one in each corner of the part that the camera sees. Their places
on the screen are known, their places in the frame are measured, and this gives the place in the
frame for any point of the screen: this is how a picture and the boxes on it are found.

A run looks at the tags twice, at the start and at the end::

    before = screen.look(camera, testcard)
    ...                                        # pictures, frames, the model
    moved = screen.check_still(before, screen.look(camera, testcard))

Points are counted from the top left edge, so the middle of the first pixel is 0.5. The screen is
upright, as the camera sees it: 320 to the right and 368 down, the first row is VIEW_TOP of the
firmware.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from stand.detection import coco

SCREEN = "tags"  # the name of the calibration screen in the firmware
CELL, MARGIN = 8, 16  # CORNER_CELL and CORNER_MARGIN in firmware/testcard/src/main.cpp
SIDE = 8 * CELL  # the black square of a tag
CORNERS = ("top left", "top right", "bottom right", "bottom left")  # tags 0, 1, 2, 3
MAX_SHIFT_PX = 2.0  # pixels of the frame, about one pixel of the screen
MAX_ERROR_PX = 1.0  # usually 0.3
SETTLE_S = 0.5  # the frame that the camera is sending may be from before the change
SHOT = Path("out/detection/screen.jpg")
PLACE_FILE = "screen.json"


def _places() -> np.ndarray:
    """The corners of the tags on the screen, shape (4 tags, 4 corners, 2).

    The TestCard draws a tag on its side, so the first corner for OpenCV is the bottom left one.
    """
    right, bottom = coco.VIEW[0] - MARGIN - SIDE, coco.VIEW[1] - MARGIN - SIDE
    starts = [(MARGIN, MARGIN), (right, MARGIN), (right, bottom), (MARGIN, bottom)]
    square = SIDE * np.array([[0, 1], [0, 0], [1, 0], [1, 1]])
    return np.array([start + square for start in starts], float)


PLACES = _places()


@dataclass(frozen=True, eq=False)
class Place:
    """The screen in one frame."""

    size: tuple[int, int]  # width and height of the frame
    tags: np.ndarray  # the corners of the tags in the frame, as in PLACES
    numbers: np.ndarray  # what _project needs
    error: float  # how far the tags are from where the numbers put them, root mean square

    def to_frame(self, points: Any) -> np.ndarray:
        """Points of the screen → the same points in the frame, shape (n, 2)."""
        half = self.size[0] / 2
        return _project(self.numbers, _scaled(points)) * half + np.array(self.size) / 2

    def to_screen(self, points: Any) -> np.ndarray:
        """Points of the frame → the same points of the screen: ``to_frame`` backwards."""
        seen = np.asarray(points, float).reshape(-1, 2) - np.array(self.size) / 2
        seen = flat = seen / (self.size[0] / 2)
        # How far the lens pulled a point depends on where it was before, so in steps: 0.1, 0.001…
        for _ in range(6):
            flat = seen / (1 - self.numbers[8] * (flat**2).sum(axis=1, keepdims=True))
        back = np.linalg.inv(np.append(self.numbers[:8], 1).reshape(3, 3))
        turned = np.column_stack([flat, np.ones(len(flat))]) @ back.T
        half = np.array(coco.VIEW) / 2
        return turned[:, :2] / turned[:, 2:] * half[1] + half

    def picture(self, width: int, height: int, points: Any = None) -> np.ndarray:
        """Points of a picture that is on the screen → the frame. By default its four corners."""
        if points is None:
            points = [(0, 0), (width, 0), (width, height), (0, height)]
        return self.to_frame(np.asarray(points, float) + corner(width, height))

    def to_picture(self, width: int, height: int, points: Any) -> np.ndarray:
        """Points of the frame → points of a picture that is on the screen."""
        return self.to_screen(points) - corner(width, height)

    @property
    def scale(self) -> float:
        """How many pixels of the frame one pixel of the screen takes, in the middle."""
        x, y = coco.VIEW[0] / 2, coco.VIEW[1] / 2
        a, b, c, d = self.to_frame([(x - 5, y), (x + 5, y), (x, y - 5), (x, y + 5)])
        return float(np.hypot(*(b - a)) + np.hypot(*(d - c))) / 20

    @property
    def cut_off(self) -> float:
        """How far the visible part of the screen sticks out of the frame, 0: all of it is there."""
        corners = self.picture(*coco.VIEW)
        return max(0.0, float(-corners.min()), float((corners - self.size).max()))


def corner(width: int, height: int) -> tuple[int, int]:
    """Where the top left corner of a picture is on the screen.

    The TestCard puts a picture in the middle: drawJpeg in the firmware.
    """
    return (coco.VIEW[0] - width + 1) // 2, (coco.VIEW[1] - height) // 2


def _scaled(points: Any) -> np.ndarray:
    """From −1 to 1 down the screen: with numbers of one size the fit below is stable."""
    half = np.array(coco.VIEW) / 2
    return (np.asarray(points, float).reshape(-1, 2) - half) / half[1]


def _project(numbers: np.ndarray, points: np.ndarray) -> np.ndarray:
    """A flat screen seen from any side (8 numbers), then the lens (1 number).

    The lens pulls the points in the more, the further they are from the middle. Without this
    number some points would be almost 3 pixels off, with it all of them are within 0.5.
    """
    turned = points @ numbers[:6].reshape(2, 3)[:, :2].T + numbers[[2, 5]]
    flat = turned / (points @ numbers[6:8, None] + 1)
    return flat * (1 - numbers[8] * (flat**2).sum(axis=1, keepdims=True))


def _fit(tags: np.ndarray, size: tuple[int, int]) -> tuple[np.ndarray, float]:
    """The numbers for _project and the error in pixels, by least squares.

    One more number is found on the way: white glows over the edge of black, so in the frame every
    tag is smaller than it should be, by about 0.3 pixels of the screen on each side.
    """
    half = size[0] / 2
    seen = (tags.reshape(-1, 2) - np.array(size) / 2) / half
    there = _scaled(PLACES)
    inside = np.sign(PLACES.mean(axis=1, keepdims=True) - PLACES).reshape(-1, 2)

    def left(p: np.ndarray) -> np.ndarray:
        return (seen - _project(p[:9], there + p[9] * inside)).ravel()

    start = cv2.findHomography(there, seen)[0]
    numbers = np.append(start.ravel()[:8] / start[2, 2], [0.0, 0.0])
    for _ in range(10):
        steps = np.eye(10) * 1e-6
        slope = np.stack([(left(numbers) - left(numbers + step)) / 1e-6 for step in steps], axis=1)
        numbers = numbers + np.linalg.lstsq(slope, left(numbers), rcond=None)[0]
    apart = left(numbers).reshape(-1, 2) * half
    return numbers[:9], float(np.sqrt((apart**2).sum(axis=1).mean()))


def save(place: Place, folder: Path) -> None:
    """Without this the frames of a run say nothing about where the picture is in them."""
    facts = {"size": place.size, "tags": place.tags.round(3).tolist()}
    (folder / PLACE_FILE).write_text(json.dumps(facts) + "\n", encoding="utf-8")


def saved(folder: Path) -> Place:
    facts = json.loads((folder / PLACE_FILE).read_text(encoding="utf-8"))
    size, tags = tuple(facts["size"]), np.array(facts["tags"])
    return Place(size, tags, *_fit(tags, size))


def find(frame: np.ndarray) -> Place:
    """The screen in a frame (BGR or grayscale) with all the four tags."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    options = cv2.aruco.DetectorParameters()
    options.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    family = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    corners, numbers, _ = cv2.aruco.ArucoDetector(family, options).detectMarkers(gray)
    found = {} if numbers is None else dict(zip(numbers.ravel().tolist(), corners, strict=True))
    if missing := [name for number, name in enumerate(CORNERS) if number not in found]:
        raise RuntimeError(f"the camera does not see the calibration tags: {', '.join(missing)}")
    # For OpenCV the middle of the first pixel is 0.
    tags = np.array([found[number].reshape(4, 2) for number in range(4)], float) + 0.5
    size = gray.shape[1], gray.shape[0]
    right, down = tags[1].mean(axis=0) - tags[0].mean(axis=0)
    if right <= abs(down):
        raise RuntimeError(
            "the screen is not upright in the frame: change vflip and hmirror of the camera"
        )
    place = Place(size, tags, *_fit(tags, size))
    if place.error > MAX_ERROR_PX:
        raise RuntimeError(
            f"the calibration tags are {place.error:.1f} px from where they should be: "
            "does something cover the screen?"
        )
    return place


def look(camera: str, testcard: str) -> Place:
    """Shows the calibration screen, takes a frame and finds the screen in it."""
    return find(shoot(camera, testcard))


def shoot(camera: str, testcard: str) -> np.ndarray:
    answer = json.loads(coco.request(f"{testcard}/api/screen?name={SCREEN}", "POST", b""))
    if answer["picture"] != SCREEN:
        raise RuntimeError("the TestCard is busy, the calibration screen is not open yet")
    time.sleep(SETTLE_S)
    frame = cv2.imdecode(np.frombuffer(coco.request(f"{camera}/capture"), np.uint8), 1)
    if frame is None:
        raise RuntimeError("the camera sent a damaged JPEG")
    return frame


def shift(before: Place, after: Place) -> float:
    """How far the tag that moved the most has moved, pixels of the frame."""
    if before.size != after.size:
        raise RuntimeError(
            f"the frame was {before.size[0]}×{before.size[1]} and became "
            f"{after.size[0]}×{after.size[1]}: somebody changed the camera mode"
        )
    # The middle of a tag: four corners together are steadier than one.
    return float(np.hypot(*(after.tags - before.tags).mean(axis=1).T).max())


def check_still(before: Place, after: Place) -> float:
    """The same as ``shift``, but a run during which the screen moved too far does not count."""
    moved = shift(before, after)
    if moved > MAX_SHIFT_PX:
        raise RuntimeError(
            f"the screen moved by {moved:.1f} px during the run, the limit is {MAX_SHIFT_PX:g}: "
            "the run does not count"
        )
    return moved


def describe(place: Place) -> str:
    points = ", ".join(f"({x:.1f}, {y:.1f})" for x, y in place.picture(*coco.VIEW))
    return "\n".join(
        [
            f"frame {place.size[0]}×{place.size[1]}, all four tags found, "
            f"error {place.error:.2f} px",
            f"one pixel of the screen is {place.scale:.2f} px of the frame",
            f"corners of the visible part of the screen: {points}",
            f"cut off by the edge of the frame: {place.cut_off:.1f} px",
        ]
    )


def outlined(frame: np.ndarray, *outlines: np.ndarray) -> np.ndarray:
    """The frame with lines drawn through the given points."""
    image = frame.copy()
    for points in outlines:
        # Drawn with an accuracy of 1/16 of a pixel. For OpenCV the middle of a pixel is a whole.
        line = np.round((points - 0.5) * 16).astype(np.int32)
        cv2.polylines(image, [line], True, (0, 200, 0), 2, cv2.LINE_AA, 4)
    return image


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find the TestCard screen in the camera frame")
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    parser.add_argument("--seconds", type=float, help="look again after this time and compare")
    args = parser.parse_args(argv)
    # Here, not at the top: these modules bring the whole video part of the stand with them.
    from stand.video.boards import only_run
    from stand.video.run import find_camera, resolve

    try:
        camera, testcard = find_camera(args.camera), resolve(args.testcard)[1]
        with only_run(camera):
            frame = shoot(camera, testcard)
            before = find(frame)
            print(describe(before))
            SHOT.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(SHOT), outlined(frame, before.picture(*coco.VIEW), *before.tags))
            print(SHOT)
            if args.seconds is not None:
                time.sleep(args.seconds)
                moved = check_still(before, look(camera, testcard))
                print(f"moved by {moved:.2f} px in {args.seconds:g} s, limit {MAX_SHIFT_PX:g}")
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
