"""Pictures changed on purpose: dark, blurred, compressed, mirrored, shifted.

A change is made to the picture that the TestCard shows, before the model sees it. The parameters
are in ``scenarios/detection/conditions.yaml``. With the same ones the picture is always the same.

Where a change moves the objects, the boxes of the model are moved back. So all the answers are in
pixels of the usual picture and can be compared with each other and with the right boxes.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml

from stand.detection import sets
from stand.detection.detector import MARGIN

LIST = sets.LISTS / "conditions.yaml"

Pixels = tuple[int, int, int, int]  # left, top, right, bottom


def _whole(image: np.ndarray) -> np.ndarray:
    return image.round().clip(0, 255).astype(np.uint8)


def less_light(image: np.ndarray, number: int, light: float, noise: float) -> np.ndarray:
    """``light`` is the share of the light that is left, ``noise`` is added after that.

    The numbers in a picture do not grow in step with the light (sRGB): with half of the light, 200
    becomes 146 and not 100. The noise of a picture depends only on the ``number`` of the picture.
    """
    value = np.arange(256) / 255
    amount = np.where(value <= 0.04045, value / 12.92, ((value + 0.055) / 1.055) ** 2.4) * light
    value = np.where(amount <= 0.0031308, amount * 12.92, 1.055 * amount ** (1 / 2.4) - 0.055)
    grain = np.random.default_rng(number).normal(0, noise, image.shape)
    return _whole((255 * value)[image] + grain)


def motion_blur(image: np.ndarray, number: int, pixels: int) -> np.ndarray:
    """Every pixel is the average of ``pixels`` neighbours in its row."""
    return cv2.blur(image, (pixels, 1), borderType=cv2.BORDER_REPLICATE)


def compression(image: np.ndarray, number: int, quality: int) -> np.ndarray:
    bgr = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
    jpeg = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])[1]
    return cv2.cvtColor(cv2.imdecode(jpeg, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)


def brightness(image: np.ndarray, number: int, times: float) -> np.ndarray:
    return _whole(image * times)


def mirror(image: np.ndarray, number: int) -> np.ndarray:
    return image[:, ::-1].copy()


def _mirror_back(box: Pixels, width: int, height: int) -> Pixels:
    left, top, right, bottom = box
    return width - 1 - right, top, width - 1 - left, bottom


def _offset(width: int, height: int, pixels: int) -> tuple[int, int]:
    """Where the left top corner of a shifted picture is inside the grey square."""
    side = max(width, height)
    left, top = (side - width) // 2, (side - height) // 2
    # A picture that is almost a square has less room, it is shifted by as much as there is.
    if width >= height:
        return left, top + min(pixels, top)
    return left + min(pixels, left), top


def shift(image: np.ndarray, number: int, pixels: int) -> np.ndarray:
    """A wide picture is moved down, a tall one to the right.

    The model gets a square, the rest of it is grey. The picture is moved into that grey part, so
    nothing goes over the edge and nothing has to be made up.
    """
    height, width = image.shape[:2]
    left, top = _offset(width, height, pixels)
    square = np.full((max(width, height),) * 2 + (3,), MARGIN, np.uint8)
    square[top : top + height, left : left + width] = image
    return square


def _shift_back(box: Pixels, width: int, height: int, pixels: int) -> Pixels:
    left, top = _offset(width, height, pixels)
    moved = np.array(box) - [left, top, left, top]
    return tuple(moved.clip(0, [width - 1, height - 1] * 2).tolist())


CHANGES: dict[str, Callable[..., np.ndarray]] = {
    f.__name__: f for f in (less_light, motion_blur, compression, brightness, mirror, shift)
}
BACK: dict[str, Callable[..., Pixels]] = {"mirror": _mirror_back, "shift": _shift_back}


@dataclass(frozen=True)
class Change:
    name: str  # dark, blur: goes to the scenario, file_pc_dark
    change: str  # the function that does it
    values: dict[str, float] = field(default_factory=dict)

    def apply(self, image: np.ndarray, number: int) -> np.ndarray:
        """``image`` is RGB, ``number`` is the number of the picture in COCO."""
        return CHANGES[self.change](image, number, **self.values)

    def back(self, box: Pixels, width: int, height: int) -> Pixels:
        """A box in the changed picture → the same place in the usual one of this size."""
        if self.change not in BACK:
            return box
        return BACK[self.change](box, width, height, **self.values)


@dataclass(frozen=True)
class Plan:
    """The whole ``conditions.yaml``."""

    dataset: str
    conditions: list[Change]
    small_below: float
    large_from: float
    sure: float
    metamorphic: list[tuple[Change, float]]  # with the share of boxes that may be lost, %


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and value > 0


def _change(where: str, name: str, fields: Any) -> Change:
    values = dict(fields) if isinstance(fields, dict) else {}
    how = values.pop("change", None)
    if how not in CHANGES:
        raise RuntimeError(f"{where}: {name}: change must be one of {', '.join(CHANGES)}")
    expected = set(inspect.signature(CHANGES[how]).parameters) - {"image", "number"}
    if set(values) != expected:
        names = ", ".join(sorted(expected)) or "nothing"
        raise RuntimeError(f"{where}: {name}: {how} takes exactly: {names}")
    if wrong := [key for key, value in values.items() if not _number(value)]:
        raise RuntimeError(f"{where}: {name}: {wrong[0]} must be a number above 0")
    return Change(name, how, values)


def read(path: Path = LIST) -> Plan:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    parts = {"dataset", "conditions", "sizes", "sure", "metamorphic"}
    if not isinstance(raw, dict) or set(raw) != parts:
        raise RuntimeError(f"{path}: expected exactly {', '.join(sorted(parts))}")
    if not sets.list_file(str(raw["dataset"])).exists():
        raise RuntimeError(f"{path}: no set {raw['dataset']}")
    sizes = raw["sizes"]
    if not isinstance(sizes, dict) or set(sizes) != {"small_below", "large_from"}:
        raise RuntimeError(f"{path}: sizes: expected exactly small_below and large_from")
    if not all(map(_number, sizes.values())) or sizes["small_below"] > sizes["large_from"]:
        raise RuntimeError(f"{path}: sizes: small objects must be smaller than the large ones")
    if not _number(raw["sure"]) or raw["sure"] >= 1:
        raise RuntimeError(f"{path}: sure must be between 0 and 1")
    metamorphic = []
    for name, fields in raw["metamorphic"].items():
        rest = dict(fields)
        limit = rest.pop("max_lost_pct", None)
        if not _number(limit) or limit >= 100:
            raise RuntimeError(f"{path}: {name}: max_lost_pct must be between 0 and 100")
        metamorphic.append((_change(str(path), name, rest), limit))
    return Plan(
        dataset=raw["dataset"],
        conditions=[_change(str(path), n, f) for n, f in raw["conditions"].items()],
        small_below=sizes["small_below"],
        large_from=sizes["large_from"],
        sure=raw["sure"],
        metamorphic=metamorphic,
    )
