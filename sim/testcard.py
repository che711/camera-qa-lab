"""The Measure screen without a TestCard: a tag with the frame number and a dot, one turn a second.

The sizes are those the firmware draws on the 480 × 320 screen (``measureTask`` in
firmware/testcard/src/main.cpp).
"""

from __future__ import annotations

import math

import cv2
import numpy as np

from stand.video.analyze.tags import TAG_COUNT, tag_cells

WIDTH, HEIGHT = 480, 320
PERIOD_MS = 50  # how long one tag stays on the screen

_CELL = 28
_TAG = slice(48, 272)  # the black square of the tag, on both axes
_DATA = slice(48 + _CELL, 272 - _CELL)  # the data cells inside it
_CIRCLE_X, _CIRCLE_Y, _CIRCLE_R = 390, 160, 73  # the dot runs along this circle
_DOT_R = 11


def draw(frame: int) -> np.ndarray:
    """The screen with frame number ``frame`` (from zero), grayscale."""
    screen = np.full((HEIGHT, WIDTH), 255, np.uint8)
    screen[_TAG, _TAG] = 0
    # The firmware draws the tag rotated 180° relative to OpenCV.
    cells = np.rot90(tag_cells()[frame % TAG_COUNT], 2).astype(np.uint8) * 255
    screen[_DATA, _DATA] = np.kron(cells, np.ones((_CELL, _CELL), np.uint8))

    angle = 2 * math.pi * (frame * PERIOD_MS % 1000) / 1000  # 0 is at the top, clockwise
    dot = (
        round(_CIRCLE_X + _CIRCLE_R * math.sin(angle)),
        round(_CIRCLE_Y - _CIRCLE_R * math.cos(angle)),
    )
    cv2.circle(screen, dot, _DOT_R, 0, cv2.FILLED)
    return screen
