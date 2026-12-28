"""Reading the AprilTag (tag36h11) from the TestCard screen.

The tag changes 20 times a second, and the camera often catches two neighboring tags in one
exposure: some of the cells come out half-transparent. An ordinary detector does not read such
frames. But the order of the tags is known, ``n + 1`` comes after ``n``, so a frame is compared with
pairs of neighboring tags right away.

The TestCard redraws the cells one after another, while the panel refreshes in its own way, so the
cells drawn earlier may have made it into an earlier refresh. They then show more of the new tag.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

import cv2
import numpy as np

TAG_COUNT = 587
TAG_CELLS = 6  # data cells per side

_GRID = TAG_CELLS + 4  # the data, the black border and the white margin around it
_CELL_PX = 16
_MIN_SIDE_PX = 40  # anything smaller leaves less than 5 pixels per cell
_MIN_CONTRAST = 30  # white minus black, out of 255
# The order in which the TestCard draws the cells (TAG_BIT_X, TAG_BIT_Y in the firmware's
# tag36h11.h). Tags in OpenCV are rotated 180° relative to the firmware, this is the OpenCV way.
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
_DRAWN = np.argsort(_DRAW_ORDER, axis=None)  # the cells in drawing order
# Root mean square deviation of the cells from the model, as a share of the contrast. In camera
# recordings the right tag gives up to 0.14, the best of the wrong ones 0.28 or more.
_MAX_ERROR = 0.16
# The next best tag must fit this many times worse.
_MIN_MARGIN = 1.5


@dataclass(frozen=True)
class TagReading:
    """What the frame shows: the tag ``first`` and, if the frame is mixed, the tag after it."""

    first: int
    share: float  # share of the next tag: 0 means only first is visible, 1 only the next one
    error: float  # deviation of the cells from the model, as a share of the contrast

    @property
    def tag(self) -> int:
        """The tag that takes up more of the frame."""
        return (self.first + (self.share >= 0.5)) % TAG_COUNT

    @property
    def mixed(self) -> bool:
        return 0.1 < self.share < 0.9


@cache
def tag_cells() -> np.ndarray:
    """The cells of all tags, shape (587, 6, 6), True is white."""
    family = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    side = TAG_CELLS + 2
    images = [cv2.aruco.generateImageMarker(family, i, side) for i in range(TAG_COUNT)]
    return np.stack(images)[:, 1:-1, 1:-1] > 127


@cache
def _pairs() -> tuple[np.ndarray, np.ndarray]:
    """For pairs (n, n + 1), cells in drawing order: those white in n + 1 and those that change."""
    old = tag_cells().reshape(TAG_COUNT, -1)[:, _DRAWN]
    new = np.roll(old, -1, axis=0)
    return new, old != new


def _order_corners(quad: np.ndarray) -> np.ndarray:
    """Clockwise from the corner closest to the origin."""
    center = quad.mean(axis=0)
    angles = np.arctan2(quad[:, 1] - center[1], quad[:, 0] - center[0])
    quad = quad[np.argsort(angles)]
    return np.roll(quad, -int(np.argmin(quad.sum(axis=1))), axis=0)


def _find_quads(gray: np.ndarray) -> list[np.ndarray]:
    """Quadrilaterals that look like the border of a tag, from the largest to the smallest."""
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
    """Brightness of the 6 × 6 cells: 0 is the black border, 1 the white margin. None: not a tag."""
    lo, hi = _CELL_PX, (_GRID - 1) * _CELL_PX
    target = np.array([[lo, lo], [hi, lo], [hi, hi], [lo, hi]], dtype=np.float32)
    size = _GRID * _CELL_PX
    flat = cv2.warpPerspective(
        gray,
        cv2.getPerspectiveTransform(quad, target),
        (size, size),
        borderMode=cv2.BORDER_REPLICATE,
    )
    # Leave out the edges of a cell: they are blurred, and the corners are not exact.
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
    """Error and share of the new tag for each rotation and each pair, shape (4, 587).

    Cells that are the same in both tags must be pure white or black. The rest have one common share
    of the new tag, or a share with a step down: before the step are the cells drawn earlier.
    """
    new, changed = _pairs()
    # The camera may stand on its side or upside down.
    x = np.stack([np.rot90(cells, turns).reshape(-1)[_DRAWN] for turns in range(4)])[:, None, :]
    share = np.where(new, x, 1 - x)  # for an unchanged cell this is 1 if it has the right color
    steady_error = np.where(changed, 0, (1 - share) ** 2).sum(axis=-1)

    # Changing cells before the step, the sum of their shares and of the squares, for every step.
    def before(values: np.ndarray) -> np.ndarray:
        return np.cumsum(np.where(changed, values, 0), axis=-1)

    count, total, squares = before(np.ones_like(share)), before(share), before(share**2)
    all_count, all_total, all_squares = count[..., -1:], total[..., -1:], squares[..., -1:]
    early = total / np.maximum(count, 1)
    late = (all_total - total) / np.maximum(all_count - count, 1)
    step_error = all_squares - count * early**2 - (all_count - count) * late**2
    # A step up is impossible. The last place means no step, it always fits.
    step_error[..., :-1][early[..., :-1] < late[..., :-1]] = np.inf

    error = steady_error + np.maximum(step_error.min(axis=-1), 0)
    return np.sqrt(error / cells.size), (all_total / all_count)[..., 0]


def match_cells(cells: np.ndarray) -> TagReading | None:
    """Finds the pair of neighboring tags that fits the 6 × 6 cell brightness. None: none fits."""
    error, share = _fit_pairs(cells)
    turn, first = np.unravel_index(int(np.argmin(error)), error.shape)
    best = float(error[turn, first])
    # Pairs (n − 1, n) and (n, n + 1) describe a clean tag n equally well: neighbors are not rivals.
    rivals = error.copy()
    rivals[turn, [(first + d) % TAG_COUNT for d in (-1, 0, 1)]] = np.inf
    if best > _MAX_ERROR or rivals.min() < best * _MIN_MARGIN:
        return None
    return TagReading(first=int(first), share=float(share[turn, first]), error=best)


def find_tag(image: np.ndarray) -> tuple[np.ndarray, TagReading] | None:
    """The corners of the black square, clockwise from the top left one, and what the tag says."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    for quad in _find_quads(gray):
        cells = _sample_cells(gray, quad)
        if cells is not None and (reading := match_cells(cells)) is not None:
            return quad, reading
    return None


def read_tag(image: np.ndarray) -> TagReading | None:
    """Reads the tag in a frame (BGR or grayscale). None: there is no tag or it is unreadable."""
    found = find_tag(image)
    return found[1] if found else None


def read_jpeg(jpeg: bytes) -> TagReading | None:
    """The same for a JPEG frame. A broken frame gives None too."""
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    return None if image is None else read_tag(image)
