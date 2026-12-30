"""The screens of the TestCard without the board, 480 × 320, as the firmware draws them.

``draw`` is Measure: a tag with the frame number, the time and the date (``measureTask`` in
firmware/testcard/src/main.cpp). ``draw_corner_tags`` is the calibration screen
(``drawCornerTags``).
"""

from __future__ import annotations

import cv2
import numpy as np

from stand.detection import screen as calibration
from stand.video.analyze.tags import TAG_COUNT, tag_cells

WIDTH, HEIGHT = 480, 320
VIEW_TOP = 84  # the first column that the camera sees: on the stand it is the top row
PERIOD_MS = 50  # how long one tag stays on the screen

_CELL = 28
_TAG = slice(48, 272), slice(104, 328)  # the black square of the tag: rows and columns
_DATA = tuple(slice(s.start + _CELL, s.stop - _CELL) for s in _TAG)  # the data cells inside it
_TIME = slice(372, 409)  # the columns with the time, to the right of the tag
_DATE = slice(414, 434)  # and with the date
DATE = "18.12.2026"  # the first commit; the pictures must not depend on the day of the run


def clock(frame: int) -> str:
    """The time on the screen with frame number ``frame``: the first one is shown at midnight."""
    seconds, ms = divmod(frame * PERIOD_MS, 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes // 60 % 24:02}:{minutes % 60:02}:{seconds:02}.{ms:03}"


def draw(frame: int) -> np.ndarray:
    """The screen with frame number ``frame`` (from zero), grayscale."""
    screen = np.full((HEIGHT, WIDTH), 255, np.uint8)
    screen[_TAG] = 0
    # The firmware draws the tag rotated 180° relative to OpenCV.
    cells = np.rot90(tag_cells()[frame % TAG_COUNT], 2).astype(np.uint8) * 255
    screen[_DATA] = np.kron(cells, np.ones((_CELL, _CELL), np.uint8))

    # On the stand the screen is upright with its left edge at the top, so the text goes up.
    line = np.full((_TIME.stop - _TIME.start, HEIGHT), 255, np.uint8)
    cv2.putText(line, clock(frame), (28, 32), cv2.FONT_HERSHEY_DUPLEX, 1.25, 0, 3, cv2.LINE_AA)
    screen[:, _TIME] = np.rot90(line)
    line = np.full((_DATE.stop - _DATE.start, HEIGHT), 255, np.uint8)
    cv2.putText(line, DATE, (94, 18), cv2.FONT_HERSHEY_DUPLEX, 0.75, 128, 1, cv2.LINE_AA)
    screen[:, _DATE] = np.rot90(line)
    return screen


def draw_corner_tags() -> np.ndarray:
    """Tags 0…3 in the corners of what the camera sees, clockwise from the top left one."""
    screen = np.full((HEIGHT, WIDTH), 255, np.uint8)
    cell, side = calibration.CELL, calibration.SIDE
    for number, corners in enumerate(calibration.PLACES):
        along, down = corners.min(axis=0).astype(int)
        x, y = VIEW_TOP + down, HEIGHT - along - side
        screen[y : y + side, x : x + side] = 0
        cells = np.rot90(tag_cells()[number], 2).astype(np.uint8) * 255
        data = np.kron(cells, np.ones((cell, cell), np.uint8))
        screen[y + cell : y + side - cell, x + cell : x + side - cell] = data
    return screen
