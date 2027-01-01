"""Scenes for the Guard screen of the TestCard: an empty room and who comes into it.

    python -m stand.guard.pictures            # the same as make guard

The board keeps them itself and plays them without the computer, to check a camera that is on
guard. The repository holds only the list with the outlines, ``scenarios/guard/scenes.yaml``: the
photos are downloaded from the COCO site.
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import yaml

from stand.detection import coco
from stand.guard import scene

LIST = Path("scenarios/guard/scenes.yaml")
CACHE = Path("ml/data/guard")
# Only 150 KB are free on the board next to the COCO pictures. With rougher colors the model is as
# certain as before.
ROOM_QUALITY = 70
COLOR_STEP = 8
NAME_SIZE, MAX_SCENES = 16, 8  # PACK_NAME and PACK_MAX in firmware/testcard/src/scene.h


@dataclass(frozen=True)
class Photo:
    id: int
    sha256: str

    def load(self, cache: Path = CACHE) -> np.ndarray:
        data = coco.original(f"photo-{self.id}", self.sha256, cache)
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


@dataclass(frozen=True)
class Scene:
    who: str  # what the camera must call them, with "dark" taken by the firmware
    room: Photo
    figure: Photo
    height: int  # of the figure on the screen, pixels
    mirror: bool  # they look to the left in the photo, and here everybody goes to the right
    outline: list[np.ndarray]


def read(path: Path = LIST) -> list[Scene]:
    scenes = [
        Scene(
            who=raw["who"],
            room=Photo(**raw["room"]),
            figure=Photo(**raw["figure"]),
            height=raw["height"],
            mirror=raw.get("mirror", False),
            outline=[np.array(part, np.float32).reshape(-1, 2) for part in raw["outline"]],
        )
        for raw in yaml.safe_load(path.read_text(encoding="utf-8"))
    ]
    for s in scenes:
        if not re.fullmatch(rf"[a-z]{{1,{NAME_SIZE - 1}}}", s.who) or s.who == "dark":
            raise RuntimeError(
                f"{path}: who: {NAME_SIZE - 1} small Latin letters at most, not dark"
            )
    if not 1 <= len(scenes) <= MAX_SCENES:
        raise RuntimeError(f"{path}: from 1 to {MAX_SCENES} scenes")
    return scenes


def small_room(photo: np.ndarray) -> bytes:
    """The room over the whole visible part of the screen, a small JPEG."""
    jpeg = scene.fill(cv2.imencode(".png", photo)[1].tobytes())
    room = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    return cv2.imencode(".jpg", room, [cv2.IMWRITE_JPEG_QUALITY, ROOM_QUALITY])[1].tobytes()


def small_figure(png: bytes, mirror: bool = False) -> bytes:
    """The same figure with fewer different colors: such a PNG is half the size."""
    figure = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED).astype(int)
    figure = np.minimum((figure + COLOR_STEP // 2) // COLOR_STEP * COLOR_STEP, 255)
    figure[figure[..., 3] == 0] = 0
    if mirror:
        figure = figure[:, ::-1]
    options = [cv2.IMWRITE_PNG_COMPRESSION, 9]
    return cv2.imencode(".png", figure.astype(np.uint8), options)[1].tobytes()


def pack(scenes: list[tuple[str, bytes, bytes]]) -> bytes:
    """One file with all the scenes: who comes, the room, the figure. See scene.h."""
    head = b"SCN1" + struct.pack("<I", len(scenes))
    head += b"".join(
        struct.pack(f"<{NAME_SIZE}s2I", who.encode(), len(room), len(figure))
        for who, room, figure in scenes
    )
    return head + b"".join(room + figure for _, room, figure in scenes)


def build(scenes: list[Scene], cache: Path = CACHE) -> bytes:
    return pack(
        [
            (
                s.who,
                small_room(s.room.load(cache)),
                small_figure(scene.cut(s.figure.load(cache), s.outline, s.height), s.mirror),
            )
            for s in scenes
        ]
    )


def upload(testcard: str, data: bytes) -> int:
    """Returns how many scenes the board has now."""
    if "guard_scenes" not in json.loads(coco.request(f"{testcard}/api/status")):
        raise RuntimeError("the TestCard has no Guard screen: it needs firmware 1.15.0 or newer")
    return json.loads(coco.request(f"{testcard}/api/guard", "POST", data))["guard_scenes"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Upload the scenes of the Guard screen")
    parser.add_argument("--testcard", default="http://tcard.local")
    args = parser.parse_args(argv)
    try:
        scenes = read()
        data = build(scenes)
        count = upload(args.testcard.rstrip("/"), data)
    except (OSError, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    who = ", ".join(s.who for s in scenes)
    print(f"{count} scenes on the board, {len(data) // 1024} KB: {who}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
