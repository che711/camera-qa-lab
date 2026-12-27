"""The Measure screen without a TestCard: a tag with the frame number and the time it was shown.

The sizes are those the firmware draws on the 480 × 320 screen (``measureTask`` in
firmware/testcard/src/main.cpp).
"""

from __future__ import annotations

import cv2
import numpy as np

from stand.video.analyze.tags import TAG_COUNT, tag_cells

WIDTH, HEIGHT = 480, 320
PERIOD_MS = 50  # how long one tag stays on the screen

_CELL = 28
_TAG = slice(48, 272)  # the black square of the tag, on both axes
_DATA = slice(48 + _CELL, 272 - _CELL)  # the data cells inside it
_TIME = slice(316, 353)  # the columns with the time, to the right of the tag


def clock(frame: int) -> str:
    """The time on the screen with frame number ``frame``: the first one is shown at midnight."""
    seconds, ms = divmod(frame * PERIOD_MS, 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes // 60 % 24:02}:{minutes % 60:02}:{seconds:02}.{ms:03}"


def draw(frame: int) -> np.ndarray:
    """The screen with frame number ``frame`` (from zero), grayscale."""
    screen = np.full((HEIGHT, WIDTH), 255, np.uint8)
    screen[_TAG, _TAG] = 0
    # The firmware draws the tag rotated 180° relative to OpenCV.
    cells = np.rot90(tag_cells()[frame % TAG_COUNT], 2).astype(np.uint8) * 255
    screen[_DATA, _DATA] = np.kron(cells, np.ones((_CELL, _CELL), np.uint8))

    # On the stand the screen is upright with its left edge at the top, so the text goes up.
    line = np.full((_TIME.stop - _TIME.start, HEIGHT), 255, np.uint8)
    cv2.putText(line, clock(frame), (28, 32), cv2.FONT_HERSHEY_DUPLEX, 1.25, 0, 3, cv2.LINE_AA)
    screen[:, _TIME] = np.rot90(line)
    return screen
