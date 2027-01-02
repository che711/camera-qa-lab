"""Many different rooms for finding motion: who comes in, who stands still, what else moves there.

    python -m stand.guard.rooms            # what is in the list
    python -m stand.guard.rooms --build    # write the list, once; needs make data

The camera must find motion in any room, so a rule is never chosen or checked in one. The rooms are
photos of COCO, chosen by eye: ``scenarios/guard/rooms.yaml``. The list with everything that happens
in them is ``scenarios/guard/visits-v1.jsonl``, one line per room. Three groups of rooms:

* ``tune``, 60 rooms: the rule is chosen on them;
* ``check``, 100 rooms: the rule is only checked on them;
* ``spare``: for a rule that was corrected after the check. They must stay unseen until then.

No figure and no thing is in two groups. Ten rooms with the fixed exposure of the camera are
followed by ten with the automatic one, so each group has half of each.

Only figures that the model on the computer names correctly in their room, in three places, are
taken. Then a missed alarm is the fault of the rule and not of the model. How many were refused is
printed.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml

from stand.detection import camera as lens
from stand.detection import coco, dataset, model, sets
from stand.detection.detector import Detector
from stand.guard import scene

FOLDER = Path(__file__).resolve().parents[2] / "scenarios" / "guard"
ROOMS, VISITS = FOLDER / "rooms.yaml", FOLDER / "visits-v1.jsonl"
TUNE, CHECK, SPARE = GROUPS = ("tune", "check", "spare")
SIZES = {TUNE: 60, CHECK: 100}  # all the others are spare
FIXED, AUTO = "fixed", "auto"  # exposure
BLOCK = 10  # rooms in a row with one exposure

WHO = ("person", "car", "person", "cat", "dog")  # who comes into the rooms, in turn
# What the model may call them: for the guard a truck and a bus are cars, a cat and a dog an animal.
NAMES = {
    "person": ("person",),
    "car": ("car", "truck", "bus"),
    "cat": ("cat", "dog"),
    "dog": ("cat", "dog"),
}
HEIGHTS = {"person": (170, 290), "car": (80, 150), "cat": (80, 150), "dog": (90, 170)}
THINGS = """chair, suitcase, umbrella, backpack, handbag, sports ball, potted plant, vase, clock,
    tv, laptop, bottle, book, kite, bench, skateboard, surfboard, bowl, cup, keyboard, toaster,
    microwave, wine glass, cell phone, bicycle"""
THING_HEIGHTS = (50, 150)
WAYS = ("slides", "swings", "put")  # across the room; to and fro in one place; appears and stays
STEPS = (15, 25, 40)  # pixels between two frames
WIDEST = 270
SURE = 0.5
LARGEST_ZOOM = 1.5  # a small outline made much bigger is only a blot


@dataclass(frozen=True)
class Figure:
    who: str
    photo: int
    outline: int  # number of the annotation in COCO
    height: int  # on the screen, pixels
    bottom: int  # the line it stands on


@dataclass(frozen=True)
class Visit:
    """One room and everything that happens in it."""

    room: int
    group: str
    exposure: str
    comes: Figure
    to_right: bool
    step: int
    stands: Figure  # was there before the camera began to watch and does not move
    stands_x: int
    thing: Figure  # neither a person nor a car nor an animal
    thing_x: int
    way: str
    lamp: str  # the side from which a lamp shines
    dim: int  # the backlight when the light is turned down, %


def chosen(path: Path = ROOMS) -> list[int]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["rooms"]


def read(path: Path = VISITS) -> list[Visit]:
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    parts = ("comes", "stands", "thing")
    return [Visit(**{k: Figure(**v) if k in parts else v for k, v in x.items()}) for x in lines]


def _by_number() -> dict[int, dict[str, Any]]:
    return {a["id"]: a for a in scene.annotations()["annotations"]}


_outlines: dict[int, dict[str, Any]] = {}


def png(figure: Figure) -> bytes:
    """The figure as the TestCard takes it."""
    if not _outlines:
        _outlines.update(_by_number())
    parts = [
        np.array(p, np.float32).reshape(-1, 2) for p in _outlines[figure.outline]["segmentation"]
    ]
    return scene.cut(_photo(figure.photo), parts, figure.height)


def _photo(number: int) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(scene.photo_file(number), np.uint8), cv2.IMREAD_COLOR)


def room(number: int) -> np.ndarray:
    """What the TestCard shows, BGR. A narrow photo may be a pixel short of the whole width."""
    jpeg = np.frombuffer(scene.fill(scene.photo_file(number)), np.uint8)
    return lens.drawn(cv2.imdecode(jpeg, cv2.IMREAD_COLOR))


def put(view: np.ndarray, figure: bytes, x: int, y: int) -> np.ndarray:
    """The picture with the figure over it, as the TestCard draws it. Any part may be outside."""
    image = cv2.imdecode(np.frombuffer(figure, np.uint8), cv2.IMREAD_UNCHANGED)
    h, w = image.shape[:2]
    left, top, right, bottom = (
        max(x, 0),
        max(y, 0),
        min(x + w, coco.VIEW[0]),
        min(y + h, coco.VIEW[1]),
    )
    out = view.copy()
    if left < right and top < bottom:
        part = image[top - y : bottom - y, left - x : right - x].astype(np.int64)
        a, back = part[..., 3:], view[top:bottom, left:right].astype(np.int64)
        out[top:bottom, left:right] = (part[..., :3] * a + back * (255 - a) + 127) // 255
    return out


# ---------- the list ----------


def _whole(a: dict[str, Any], image: dict[str, Any], side: int) -> bool:
    """The outline is in one piece and not cut off by the edge of the photo."""
    x, y, w, h = a["bbox"]
    inside = x > 2 and y > 2 and x + w < image["width"] - 2 and y + h < image["height"] - 2
    one = not a["iscrowd"] and len(a["segmentation"]) == 1
    return one and inside and max(w, h) >= side and min(w, h) >= 40 and a["area"] > 0.3 * w * h


def _pool(names: tuple[str, ...], photos: set[int], side: int) -> list[dict[str, Any]]:
    """The biggest suitable outline of every photo, in a random order that is always the same."""
    everything = scene.annotations()
    images = {i["id"]: i for i in everything["images"]}
    numbers = {c["id"] for c in everything["categories"] if c["name"] in names}
    best: dict[int, dict[str, Any]] = {}
    for a in everything["annotations"]:
        number = a["image_id"]
        good = number in photos and a["category_id"] in numbers and _whole(a, images[number], side)
        if good and (number not in best or a["area"] > best[number]["area"]):
            best[number] = a
    found = [best[n] for n in sorted(best)]
    random.Random(6).shuffle(found)
    return found


def _sized(who: str, a: dict[str, Any], limits: tuple[int, int], rnd: random.Random) -> Figure:
    w, h = a["bbox"][2:]
    height = min(rnd.randint(*limits), int(h * LARGEST_ZOOM), int(WIDEST * h / w))
    return Figure(who, a["image_id"], a["id"], height, scene.FLOOR - rnd.randint(0, 40))


def _named(detector: Detector, view: np.ndarray, figure: Figure, image: bytes, x: int) -> bool:
    picture = put(view, image, x, figure.bottom - figure.height)
    found = detector(picture[:, :, ::-1])
    w = scene.size_of(image)[0]
    return any(
        d.name in NAMES[figure.who]
        and d.score >= SURE
        and x - 30 < (d.box[0] + d.box[2]) / 2 < x + w + 30
        for d in found
    )


def build() -> None:
    if VISITS.exists():
        raise RuntimeError(f"{VISITS} is already there: a change needs a new version")
    numbers = dataset.shuffled([dataset.Picture(n, 0, 0) for n in chosen()])
    offline, empty = ({s.id for s in sets.read(n)} for n in (sets.OFFLINE, sets.EMPTY))
    pools = {who: _pool(NAMES[who] if who == "car" else (who,), offline, 130) for who in set(WHO)}
    things = _pool(tuple(n.strip() for n in THINGS.split(",")), empty - set(chosen()), 90)
    things += _pool(tuple(n.strip() for n in THINGS.split(",")[:8]), offline, 90)
    detector, tried, taken = Detector(model.fetch()), Counter(), Counter()
    used: set[int] = set()
    seen: set[int] = set()
    plans: list[dict[str, Any]] = []
    for n, picture in enumerate(numbers):
        group = TUNE if n < SIZES[TUNE] else CHECK if n < sum(SIZES.values()) else SPARE
        rnd, view, who = random.Random(picture.id), room(picture.id), WHO[n % len(WHO)]
        for a in list(pools[who]):
            if a["image_id"] in used:
                continue
            figure = _sized(who, a, HEIGHTS[who], rnd)
            image = png(figure)
            free = coco.VIEW[0] - scene.size_of(image)[0]
            named = all(_named(detector, view, figure, image, free * k // 2) for k in range(3))
            if a["id"] not in seen:  # only the first room counts, otherwise it is not a random one
                seen.add(a["id"])
                tried[who] += 1
                taken[who] += named
            pools[who].remove(a)
            if named:
                break
            pools[who].append(a)  # it may be seen better in another room
        else:
            raise RuntimeError(f"room {picture.id}: the model names no {who} that is left")
        used.add(a["image_id"])
        while (a := things.pop(0))["image_id"] in used:
            pass
        used.add(a["image_id"])
        names = {c["id"]: c["name"] for c in scene.annotations()["categories"]}
        thing = _sized(names[a["category_id"]], a, THING_HEIGHTS, rnd)
        room_left = coco.VIEW[0] - scene.size_of(png(thing))[0]
        plans.append(
            {
                "room": picture.id,
                "group": group,
                "exposure": (FIXED, AUTO)[n // BLOCK % 2],
                "comes": figure,
                "to_right": rnd.random() < 0.5,
                "step": rnd.choice(STEPS),
                "thing": thing,
                "thing_x": rnd.randint(20, max(21, room_left - 20)),
                "way": WAYS[n % len(WAYS)],
                "lamp": rnd.choice(("left", "right")),
                "dim": rnd.choice((30, 50, 70)),
            }
        )
        if (n + 1) % 50 == 0:
            print(f"rooms: {n + 1} of {len(numbers)}", flush=True)
    visits = []
    for n, plan in enumerate(plans):
        # Somebody of the same group who comes into another room, so nobody is in two groups.
        others = [p["comes"] for p in plans if p["group"] == plan["group"] and p is not plan]
        rnd, view = random.Random(-plan["room"]), room(plan["room"])
        wanted = WHO[(n + 2) % len(WHO)]
        rnd.shuffle(others)
        others.sort(key=lambda f: f.who != wanted)
        for figure in others:
            image = png(figure)
            x = rnd.randint(0, coco.VIEW[0] - scene.size_of(image)[0])
            if _named(detector, view, figure, image, x):
                break
        visits.append(Visit(**plan, stands=figure, stands_x=x))
    text = "".join(json.dumps(asdict(v), separators=(", ", ": ")) + "\n" for v in visits)
    VISITS.write_text(text, encoding="utf-8")
    for who, count in taken.items():
        print(f"{who}: the model named {count} of {tried[who]} random figures in all three places")


def summary(visits: list[Visit]) -> str:
    lines = []
    for group in GROUPS:
        ours = [v for v in visits if v.group == group]
        who = Counter(v.comes.who for v in ours)
        automatic = sum(v.exposure == AUTO for v in ours)
        names = ", ".join(f"{count} {name}" for name, count in who.most_common())
        lines.append(
            f"{group}: {len(ours)} rooms, {automatic} with the automatic exposure; {names}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rooms for finding motion and what happens there")
    parser.add_argument("--build", action="store_true", help="write the list, needs make data")
    args = parser.parse_args(argv)
    try:
        if args.build:
            build()
        print(summary(read()))
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
