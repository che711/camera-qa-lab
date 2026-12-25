"""Экран Measure без TestCard: метка с номером кадра и точка, оборот за секунду.

Размеры те же, что рисует прошивка на экране 480 × 320 (``measureTask`` в
firmware/testcard/src/main.cpp).
"""

from __future__ import annotations

import math

import cv2
import numpy as np

from stand.video.analyze.tags import TAG_COUNT, tag_cells

WIDTH, HEIGHT = 480, 320
PERIOD_MS = 50  # столько на экране висит одна метка

_CELL = 28
_TAG = slice(48, 272)  # чёрный квадрат метки, по обеим осям
_DATA = slice(48 + _CELL, 272 - _CELL)  # клетки с данными внутри него
_CIRCLE_X, _CIRCLE_Y, _CIRCLE_R = 390, 160, 73  # по этому кругу бежит точка
_DOT_R = 11


def draw(frame: int) -> np.ndarray:
    """Экран с кадром номер ``frame`` (с нуля), оттенки серого."""
    screen = np.full((HEIGHT, WIDTH), 255, np.uint8)
    screen[_TAG, _TAG] = 0
    # Прошивка рисует метку повёрнутой на 180° относительно OpenCV.
    cells = np.rot90(tag_cells()[frame % TAG_COUNT], 2).astype(np.uint8) * 255
    screen[_DATA, _DATA] = np.kron(cells, np.ones((_CELL, _CELL), np.uint8))

    angle = 2 * math.pi * (frame * PERIOD_MS % 1000) / 1000  # 0 — вверху, по часовой стрелке
    dot = (
        round(_CIRCLE_X + _CIRCLE_R * math.sin(angle)),
        round(_CIRCLE_Y - _CIRCLE_R * math.cos(angle)),
    )
    cv2.circle(screen, dot, _DOT_R, 0, cv2.FILLED)
    return screen
