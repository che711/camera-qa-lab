"""A figure that moves over a still background on the TestCard, and the signal of a motion sensor.

    python -m stand.guard.scene                          # a person walks through a room
    python -m stand.guard.scene --figure 80666           # the same for a cat
    python -m stand.guard.scene --stop 5                 # comes in, stands for 5 seconds, leaves
    python -m stand.guard.scene --signal 3               # only the signal, 3 seconds

With two pictures one after another everything the camera sees would change at once. Here it changes
only where the figure is, as in a real room.

Figures are cut out of COCO photos by their outlines, so ``make data`` is needed once. Coordinates
are pixels of what the camera sees, 320 × 368, from the left top corner; x and y are the left top
corner of the figure.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import zipfile
from functools import cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from stand.detection import coco, dataset

KINDS = ("person", "car", "cat", "dog")
WALKER = 273760  # a person in full height, in the middle of a step
ROOM = 632  # a bedroom without people and animals
HEIGHT = 250
FLOOR = 358  # the figure stands on this line
CROSSING_S = 4.0
POLL_S = 0.1


@cache
def _annotations() -> dict[str, Any]:
    path = dataset.ROOT / dataset.ANNOTATIONS
    if not path.exists():
        raise RuntimeError(f"no {path}: run make data")
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read("annotations/instances_val2017.json"))


def outline(photo: int) -> tuple[str, list[np.ndarray]]:
    """What the biggest person, car, cat or dog of the photo is, and its outline."""
    names = {c["id"]: c["name"] for c in _annotations()["categories"]}
    found = [
        a
        for a in _annotations()["annotations"]
        if a["image_id"] == photo and not a["iscrowd"] and names[a["category_id"]] in KINDS
    ]
    if not found:
        raise RuntimeError(f"no person, car, cat or dog in the photo {photo}")
    biggest = max(found, key=lambda a: a["area"])
    return names[biggest["category_id"]], [
        np.array(part, np.float32).reshape(-1, 2) for part in biggest["segmentation"]
    ]


def cut(photo: np.ndarray, parts: list[np.ndarray], height: int) -> bytes:
    """A PNG with what is inside the outline, this high; everything else is transparent."""
    mask = np.zeros(photo.shape[:2], np.uint8)
    cv2.fillPoly(mask, [np.round(part).astype(np.int32) for part in parts], 255)
    x, y, w, h = cv2.boundingRect(mask)
    scale = min(height / h, coco.VIEW[0] / w)
    size = max(1, round(w * scale)), max(1, round(h * scale))
    part = np.dstack([photo, mask])[y : y + h, x : x + w].astype(np.float32)
    # Colors outside the outline must not get into the edge when the picture is made smaller.
    part[..., :3] *= part[..., 3:] / 255
    how = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    part = cv2.resize(part, size, interpolation=how).reshape(size[1], size[0], 4)
    part[..., :3] /= np.maximum(part[..., 3:], 1) / 255
    return cv2.imencode(".png", part.clip(0, 255).round().astype(np.uint8))[1].tobytes()


def size_of(png: bytes) -> tuple[int, int]:
    h, w = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED).shape[:2]
    return w, h


def photo_file(number: int) -> bytes:
    """The photo from the sets that are already here, or from the COCO site."""
    for folder in ("val", "empty"):
        path = dataset.ROOT / "images" / folder / f"{number:012d}.jpg"
        if path.exists():
            return path.read_bytes()
    return coco.request(coco.SOURCE.format(number))


def fill(jpeg: bytes) -> bytes:
    """The middle of the photo over the whole visible part of the screen, without black margins."""
    photo = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    h, w = photo.shape[:2]
    scale = min(w / coco.VIEW[0], h / coco.VIEW[1])
    cw, ch = round(coco.VIEW[0] * scale), round(coco.VIEW[1] * scale)
    x, y = (w - cw) // 2, (h - ch) // 2
    return coco.for_screen(cv2.imencode(".png", photo[y : y + ch, x : x + cw])[1].tobytes())


def _post(testcard: str, path: str, body: bytes | None = None) -> dict[str, Any]:
    return json.loads(coco.request(f"{testcard}/api/{path}", "POST", body))


def send(testcard: str, room: bytes, figure: bytes) -> None:
    """The background, a JPEG, appears at once; the figure, a PNG, when it starts to move."""
    coco.show(testcard, "room", room)
    _post(testcard, "figure", figure)


def move(
    testcard: str, to: tuple[int, int], seconds: float, start: tuple[int, int] | None = None
) -> dict[str, Any]:
    """Starts a move and returns when its first frame is on the screen.

    Without ``start`` the figure goes on from where it stands; with 0 seconds it is there at once.
    """
    before = json.loads(coco.request(f"{testcard}/api/live"))["scene"]
    place = f"&from_x={start[0]}&from_y={start[1]}" if start else ""
    ms = round(1000 * seconds)
    scene = _post(testcard, f"move?x={to[0]}&y={to[1]}&ms={ms}{place}")["scene"]
    started = (scene["move"] if scene else 0) - (before["move"] if before else 0)
    if started != 1:  # 2: the answer was lost on the way, and the request was repeated
        raise RuntimeError(f"the figure must start once, and it started {max(started, 0)} times")
    return scene


def wait(testcard: str, seconds: float) -> dict[str, Any]:
    """Waits until the move that takes this long is over. Returns its times, by the board clock."""
    deadline = time.monotonic() + seconds + 5
    while time.monotonic() < deadline:
        scene = json.loads(coco.request(f"{testcard}/api/live"))["scene"]
        if not scene:
            raise RuntimeError("another screen was opened on the TestCard")
        if not scene["moving"]:
            return scene
        time.sleep(POLL_S)
    raise RuntimeError("the figure has not come to its place")


def signal(testcard: str, seconds: float) -> dict[str, Any]:
    """The pin that plays the motion sensor is up for so long; 0 lowers it."""
    return _post(testcard, f"signal?ms={round(1000 * seconds)}")["signal"]


def walk(testcard: str, size: tuple[int, int], crossing: float, stop: float) -> dict[str, Any]:
    """From the left edge to the right one, with a stop in the middle. Returns the last times."""
    w, h = size
    y = FLOOR - h
    out, middle = coco.VIEW[0], (coco.VIEW[0] - w) // 2
    if not stop:
        move(testcard, (out, y), crossing, (-w, y))
        return wait(testcard, crossing)
    move(testcard, (middle, y), crossing / 2, (-w, y))
    wait(testcard, crossing / 2)
    time.sleep(stop)
    move(testcard, (out, y), crossing / 2)
    return wait(testcard, crossing / 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A figure moves over a room on the TestCard")
    parser.add_argument("--figure", type=int, default=WALKER, help="number of the photo in COCO")
    parser.add_argument("--room", type=int, default=ROOM, help="number of the background in COCO")
    parser.add_argument("--height", type=int, default=HEIGHT, help="of the figure, pixels")
    parser.add_argument("--seconds", type=float, default=CROSSING_S, help="from edge to edge")
    parser.add_argument("--stop", type=float, default=0, help="seconds to stand in the middle")
    parser.add_argument("--signal", type=float, help="only raise the signal for so many seconds")
    parser.add_argument("--save", type=Path, help="only write the figure and the room here")
    parser.add_argument("--testcard", default="http://tcard.local")
    args = parser.parse_args(argv)
    testcard = args.testcard.rstrip("/")
    try:
        if args.signal is not None:
            signal(testcard, args.signal)
            print(f"the signal is up for {args.signal:g} s")
            return 0
        kind, parts = outline(args.figure)
        photo = cv2.imdecode(np.frombuffer(photo_file(args.figure), np.uint8), cv2.IMREAD_COLOR)
        figure, room = cut(photo, parts, args.height), fill(photo_file(args.room))
        if args.save:
            args.save.mkdir(parents=True, exist_ok=True)
            (args.save / f"{kind}-{args.figure}.png").write_bytes(figure)
            (args.save / f"room-{args.room}.jpg").write_bytes(room)
            return 0
        send(testcard, room, figure)
        times = walk(testcard, size_of(figure), args.seconds, args.stop)
    except (OSError, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    seen = (times["left_us"] - times["entered_us"]) / 1e6
    print(f"{kind}: in sight for {seen:.2f} s, the slowest frame {times['draw_us'] / 1000:.0f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
