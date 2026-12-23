"""Чтение метки AprilTag (tag36h11) с экрана TestCard.

Метка меняется 20 раз в секунду, и за одну выдержку камера часто захватывает две соседние:
часть клеток выходит полупрозрачной. Обычный детектор такие кадры не читает. Но порядок меток
известен, после ``n`` идёт ``n + 1``, поэтому кадр сравнивается сразу с парами соседних меток.

TestCard перерисовывает клетки по очереди, а матрица обновляется по-своему, поэтому клетки,
нарисованные раньше, могли попасть в более раннее обновление. Доля новой метки у них тогда больше.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

import cv2
import numpy as np

TAG_COUNT = 587
TAG_CELLS = 6  # клеток с данными по стороне

_GRID = TAG_CELLS + 4  # данные, чёрная рамка и белое поле вокруг неё
_CELL_PX = 16
_MIN_SIDE_PX = 40  # меньше — на клетку приходится меньше 5 пикселей
_MIN_CONTRAST = 30  # белое минус чёрное, из 255
# В каком порядке TestCard рисует клетки (TAG_BIT_X, TAG_BIT_Y в tag36h11.h прошивки). Метки
# в OpenCV повёрнуты на 180° относительно прошивки, здесь — ориентация OpenCV.
_DRAW_ORDER = np.array(
    [
        [18, 19, 20, 21, 22, 27],
        [13, 23, 24, 25, 32, 28],
        [12, 16, 26, 35, 33, 29],
        [11, 15, 17, 8, 34, 30],
        [10, 14, 7, 6, 5, 31],
        [9, 4, 3, 2, 1, 0],
    ]
)
_DRAWN = np.argsort(_DRAW_ORDER, axis=None)  # клетки в порядке рисования
# Среднеквадратичное отклонение клеток от модели, доля контраста. На записях с камеры верная
# метка даёт до 0.14, лучшая из неверных — от 0.28.
_MAX_ERROR = 0.16
# Во столько раз следующая по качеству метка должна подходить хуже.
_MIN_MARGIN = 1.5


@dataclass(frozen=True)
class TagReading:
    """Что видно в кадре: метка ``first`` и, если кадр смешанный, следующая за ней."""

    first: int
    share: float  # доля следующей метки: 0 — видна только first, 1 — только следующая
    error: float  # отклонение клеток от модели, доля контраста

    @property
    def tag(self) -> int:
        """Метка, которой в кадре больше."""
        return (self.first + (self.share >= 0.5)) % TAG_COUNT

    @property
    def mixed(self) -> bool:
        return 0.1 < self.share < 0.9


@cache
def tag_cells() -> np.ndarray:
    """Клетки всех меток, форма (587, 6, 6), True — белая."""
    family = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    side = TAG_CELLS + 2
    images = [cv2.aruco.generateImageMarker(family, i, side) for i in range(TAG_COUNT)]
    return np.stack(images)[:, 1:-1, 1:-1] > 127


@cache
def _pairs() -> tuple[np.ndarray, np.ndarray]:
    """Для пар (n, n + 1), клетки в порядке рисования: белые в n + 1 и меняющиеся."""
    old = tag_cells().reshape(TAG_COUNT, -1)[:, _DRAWN]
    new = np.roll(old, -1, axis=0)
    return new, old != new


def _order_corners(quad: np.ndarray) -> np.ndarray:
    """По часовой стрелке от угла, ближайшего к началу координат."""
    center = quad.mean(axis=0)
    angles = np.arctan2(quad[:, 1] - center[1], quad[:, 0] - center[0])
    quad = quad[np.argsort(angles)]
    return np.roll(quad, -int(np.argmin(quad.sum(axis=1))), axis=0)


def _find_quads(gray: np.ndarray) -> list[np.ndarray]:
    """Четырёхугольники, похожие на рамку метки, от большего к меньшему."""
    _, dark = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    contours = cv2.findContours(dark, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]
    found = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < _MIN_SIDE_PX**2:
            continue
        quad = cv2.approxPolyDP(contour, 0.03 * cv2.arcLength(contour, True), True)
        if len(quad) == 4 and cv2.isContourConvex(quad):
            found.append((area, quad.reshape(4, 2).astype(np.float32)))
    found.sort(key=lambda item: -item[0])
    return [_order_corners(quad) for _, quad in found]


def _sample_cells(gray: np.ndarray, quad: np.ndarray) -> np.ndarray | None:
    """Яркость клеток 6 × 6: 0 — чёрная рамка, 1 — белое поле. None — это не метка."""
    lo, hi = _CELL_PX, (_GRID - 1) * _CELL_PX
    target = np.array([[lo, lo], [hi, lo], [hi, hi], [lo, hi]], dtype=np.float32)
    size = _GRID * _CELL_PX
    flat = cv2.warpPerspective(
        gray,
        cv2.getPerspectiveTransform(quad, target),
        (size, size),
        borderMode=cv2.BORDER_REPLICATE,
    )
    # Края клетки не берём: там размытие и неточность углов.
    edge = _CELL_PX // 4
    cells = flat.reshape(_GRID, _CELL_PX, _GRID, _CELL_PX)[:, edge:-edge, :, edge:-edge]
    means = cells.mean(axis=(1, 3))

    inner = means[1:-1, 1:-1]
    field = np.concatenate([means[0], means[-1], means[1:-1, 0], means[1:-1, -1]])
    frame = np.concatenate([inner[0], inner[-1], inner[1:-1, 0], inner[1:-1, -1]])
    white, black = float(np.median(field)), float(np.median(frame))
    if white - black < _MIN_CONTRAST or frame.max() > (white + black) / 2:
        return None
    return np.clip((inner[1:-1, 1:-1] - black) / (white - black), 0, 1)


def _fit_pairs(cells: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Ошибка и доля новой метки для каждого поворота и каждой пары, форма (4, 587).

    Клетки, одинаковые в обеих метках, должны быть чисто белыми или чёрными. У остальных доля
    новой метки одна на всех или со скачком вниз: до него — клетки, нарисованные раньше.
    """
    new, changed = _pairs()
    # Камера может стоять боком или вверх ногами.
    x = np.stack([np.rot90(cells, turns).reshape(-1)[_DRAWN] for turns in range(4)])[:, None, :]
    share = np.where(new, x, 1 - x)  # у неизменной клетки это 1, если она нужного цвета
    steady_error = np.where(changed, 0, (1 - share) ** 2).sum(axis=-1)

    # Сколько меняющихся клеток до скачка, сумма их долей и сумма квадратов — для всех мест скачка.
    def before(values: np.ndarray) -> np.ndarray:
        return np.cumsum(np.where(changed, values, 0), axis=-1)

    count, total, squares = before(np.ones_like(share)), before(share), before(share**2)
    all_count, all_total, all_squares = count[..., -1:], total[..., -1:], squares[..., -1:]
    early = total / np.maximum(count, 1)
    late = (all_total - total) / np.maximum(all_count - count, 1)
    step_error = all_squares - count * early**2 - (all_count - count) * late**2
    # Скачок вверх невозможен. Последнее место — скачка нет, оно подходит всегда.
    step_error[..., :-1][early[..., :-1] < late[..., :-1]] = np.inf

    error = steady_error + np.maximum(step_error.min(axis=-1), 0)
    return np.sqrt(error / cells.size), (all_total / all_count)[..., 0]


def match_cells(cells: np.ndarray) -> TagReading | None:
    """Подбирает пару соседних меток под яркость клеток 6 × 6. None — ни одна не подходит."""
    error, share = _fit_pairs(cells)
    turn, first = np.unravel_index(int(np.argmin(error)), error.shape)
    best = float(error[turn, first])
    # Чистую метку n одинаково описывают пары (n − 1, n) и (n, n + 1): соседи — не соперники.
    rivals = error.copy()
    rivals[turn, [(first + d) % TAG_COUNT for d in (-1, 0, 1)]] = np.inf
    if best > _MAX_ERROR or rivals.min() < best * _MIN_MARGIN:
        return None
    return TagReading(first=int(first), share=float(share[turn, first]), error=best)


def read_tag(image: np.ndarray) -> TagReading | None:
    """Читает метку в кадре (BGR или оттенки серого). None — метки нет или она не читается."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    for quad in _find_quads(gray):
        cells = _sample_cells(gray, quad)
        if cells is not None and (reading := match_cells(cells)) is not None:
            return reading
    return None


def read_jpeg(jpeg: bytes) -> TagReading | None:
    """То же для кадра JPEG. Битый кадр — тоже None."""
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    return None if image is None else read_tag(image)
