"""The model on the computer: a picture in, boxes out, the same way as on the camera.

The model gives raw numbers, not boxes. Boxes are made of them by separate code, and here it repeats
the code of the board step by step. Otherwise the stand would measure the difference between two
programs and not between two models. The source is esp-dl of 2026-11-30, commit 41044a0:

* ``coco_detect.cpp``: the thresholds and the grey margins;
* ``dl_image_preprocessor.cpp``, ``dl_image_process.cpp``: fitting the picture into the input;
* ``dl_detect_yolo11_postprocessor.cpp``, ``dl_detect_postprocessor.cpp``: making the boxes.

The board counts in 32-bit numbers and cuts the fractional part off, so the same is done here.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort

INPUT = 320  # the input is a square of this size
MARGIN = 114  # grey, fills what the picture does not cover
STRIDES = (8, 16, 32)  # the model looks at the picture through three grids: a cell is this many px
STEPS = 16  # a side of a box is 16 numbers: how likely it is 0, 1 … 15 cells away from the centre
OUTPUTS = ("box0", "score0", "box1", "score1", "box2", "score2")

# The place in the list is the class number.
_NAMES = """person, bicycle, car, motorcycle, airplane, bus, train, truck, boat, traffic light,
    fire hydrant, stop sign, parking meter, bench, bird, cat, dog, horse, sheep, cow, elephant,
    bear, zebra, giraffe, backpack, umbrella, handbag, tie, suitcase, frisbee, skis, snowboard,
    sports ball, kite, baseball bat, baseball glove, skateboard, surfboard, tennis racket, bottle,
    wine glass, cup, fork, knife, spoon, bowl, banana, apple, sandwich, orange, broccoli, carrot,
    hot dog, pizza, donut, cake, chair, couch, potted plant, bed, dining table, toilet, tv, laptop,
    mouse, remote, keyboard, cell phone, microwave, oven, toaster, sink, refrigerator, book, clock,
    vase, scissors, teddy bear, hair drier, toothbrush"""
NAMES = tuple(name.strip() for name in _NAMES.split(","))


@dataclass(frozen=True)
class Settings:
    """The numbers from ``coco_detect.cpp``."""

    score: float = 0.25  # a box must be more certain than this
    overlap: float = 0.7  # of two boxes that overlap more than this, one is a repeat
    boxes: int = 10  # no more boxes for one picture, all 80 classes together


@dataclass(frozen=True)
class Detection:
    name: str
    score: float
    box: tuple[int, int, int, int]  # left, top, right, bottom in pixels of the picture


@dataclass(frozen=True)
class Place:
    """Where the picture lies inside the input square."""

    left: int
    top: int
    width: int
    height: int


def place(width: int, height: int) -> Place:
    """The biggest size that fits into the square with the same proportions, in the middle."""
    scale_x, scale_y = np.float32(INPUT) / np.float32([width, height])
    if scale_x < scale_y:
        inside = int(scale_x * np.float32(height))
        return Place(0, (INPUT - inside) // 2, INPUT, inside)
    inside = int(scale_y * np.float32(width))
    return Place((INPUT - inside) // 2, 0, inside, INPUT)


def fit(image: np.ndarray, where: Place) -> np.ndarray:
    """The input square. A picture that is too big loses pixels, they are not averaged."""

    def taken(size: int, inside: int) -> np.ndarray:
        step = np.float32(size) / np.float32(inside)
        return np.minimum((np.arange(inside, dtype=np.float32) * step).astype(int), size - 1)

    height, width = image.shape[:2]
    square = np.full((INPUT, INPUT, 3), MARGIN, np.uint8)
    rows, columns = taken(height, where.height), taken(width, where.width)
    square[where.top :, where.left :][: where.height, : where.width] = image[rows[:, None], columns]
    return square


def raw_limit(limit: float) -> np.float32:
    """The limit for a score as a limit for the raw number that the score is made of."""
    return np.float32(-np.log(1 / limit - 1))


def decode(
    outputs: list[np.ndarray], limits: Sequence[float], where: Place, width: int, height: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Raw numbers → all the boxes that are certain enough: class, score, corners in the picture.

    ``limits`` are for the raw numbers, one for each of the three grids.
    """
    classes, scores, corners = [], [], []
    back = np.float32([width, height, width, height]) / np.float32(
        [where.width, where.height, where.width, where.height]
    )
    margin = np.float32([where.left, where.top, where.left, where.top])
    grids = zip(STRIDES, outputs[0::2], outputs[1::2], limits, strict=True)
    for stride, box, score, limit in grids:
        score = score[0].transpose(1, 2, 0)
        y, x, c = np.nonzero(score > limit)
        # How far the sides are from the centre of the cell: the average of 0…15 by likelihood.
        likely = box[0].transpose(1, 2, 0)[y, x].reshape(-1, 4, STEPS)
        likely = np.exp(likely - likely.max(axis=2, keepdims=True))
        likely /= likely.sum(axis=2, keepdims=True)
        sides = (likely * np.arange(STEPS, dtype=np.float32)).sum(axis=2) * np.float32(stride)
        centre = np.stack([x, y, x, y], axis=1).astype(np.float32) * stride + stride // 2
        ends = centre + sides * np.float32([-1, -1, 1, 1])
        classes.append(c)
        scores.append(1 / (1 + np.exp(-score[y, x, c])))
        corners.append(((ends - margin) * back).astype(int))
    return np.concatenate(classes), np.concatenate(scores), np.concatenate(corners)


def suppress(scores: np.ndarray, corners: np.ndarray, settings: Settings) -> list[int]:
    """Non-maximum suppression: which boxes stay, from the most certain one.

    The board does not look at the class: a cat box removes a dog box in the same place.
    """
    left, top, right, bottom = corners.T
    area = (right - left + 1) * (bottom - top + 1)
    rest = np.argsort(-scores, kind="stable")
    kept: list[int] = []
    while len(rest) and len(kept) < settings.boxes:
        best, rest = rest[0], rest[1:]
        kept.append(int(best))
        w = np.minimum(right[best], right[rest]) - np.maximum(left[best], left[rest]) + 1
        h = np.minimum(bottom[best], bottom[rest]) - np.maximum(top[best], top[rest]) + 1
        common = np.maximum(w, 0) * np.maximum(h, 0)
        overlap = (common / (area[best] + area[rest] - common)).astype(np.float32)
        rest = rest[overlap <= np.float32(settings.overlap)]
    return kept


def boxes(
    outputs: list[np.ndarray], limits: Sequence[float], width: int, height: int, settings: Settings
) -> list[Detection]:
    """Raw numbers → the answer for a picture of this size."""
    classes, scores, corners = decode(outputs, limits, place(width, height), width, height)
    found = suppress(scores, corners, settings)
    # The edges are cut only now: the board looks for repeats before that.
    inside = corners.clip(0, [width - 1, height - 1] * 2)
    return [
        Detection(NAMES[classes[n]], float(scores[n]), tuple(inside[n].tolist())) for n in found
    ]


class Detector:
    """One model file. May be called from several threads at once."""

    def __init__(self, path: Path, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1  # the pictures are shared between threads, not one picture
        data = path.read_bytes()
        try:
            self.session = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
        except Exception as e:  # the errors of onnxruntime have no common class
            raise RuntimeError(f"{path}: not a model: {e}") from e
        shapes = {o.name: list(o.shape) for o in self.session.get_outputs()}
        expected = {
            f"{kind}{n}": [1, depth, INPUT // stride, INPUT // stride]
            for n, stride in enumerate(STRIDES)
            for kind, depth in (("box", 4 * STEPS), ("score", len(NAMES)))
        }
        takes = [list(i.shape) for i in self.session.get_inputs()]
        if shapes != expected or takes != [[1, 3, INPUT, INPUT]]:
            raise RuntimeError(f"{path}: not the inputs and outputs of the Espressif YOLO11n 320")

    def raw(self, square: np.ndarray) -> list[np.ndarray]:
        """The six arrays that the model gives for the input square, in the order of OUTPUTS."""
        name = self.session.get_inputs()[0].name
        given = square.astype(np.float32).transpose(2, 0, 1)[None] / 255
        return self.session.run(list(OUTPUTS), {name: given})

    def __call__(self, image: np.ndarray) -> list[Detection]:
        """``image`` is RGB, height × width × 3."""
        height, width = image.shape[:2]
        where = place(width, height)
        limits = [raw_limit(self.settings.score)] * len(STRIDES)
        return boxes(self.raw(fit(image, where)), limits, width, height, self.settings)
