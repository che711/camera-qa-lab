"""Sets of pictures that the model is checked on: lists with versions and checksums.

    python -m stand.detection.sets             # download the pictures of all the sets
    python -m stand.detection.sets --build     # write the lists; needs make data

* ``smoke-v1``: 50 pictures out of ``offline-v1``, a quick check that everything works;
* ``offline-v1``: all the suitable pictures of COCO val2017, the release decision is made on them;
* ``empty-v1``: 1000 pictures without people, cars, cats and dogs, for counting false alarms.

A list is ``scenarios/detection/<set>.jsonl``, one line per picture. The boxes are in pixels of the
original file: class, left, top, width, height::

    {"id": 139, "sha256": "…", "width": 640, "height": 426,
     "boxes": [["person", 412.8, 157.61, 53.05, 138.01]]}

A finished list never changes. Any correction is a new version, ``offline-v2``: results on
different versions cannot be compared.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path

import cv2

from stand.detection import coco, dataset

LISTS = Path(__file__).resolve().parents[2] / "scenarios" / "detection"
IMAGES = dataset.ROOT / "images"
SMOKE, OFFLINE, EMPTY = "smoke-v1", "offline-v1", "empty-v1"
SETS = (SMOKE, OFFLINE, EMPTY)

SMOKE_PICTURES = 50
SMOKE_PER_CLASS = 13  # four classes, 52 pictures: the last two are dropped
EMPTY_PICTURES = 1000


@dataclass(frozen=True)
class Sample:
    """One picture of a set and what is in it."""

    id: int
    sha256: str
    width: int
    height: int
    boxes: list[list[str | float]]  # class, left, top, width, height


def list_file(name: str) -> Path:
    return LISTS / f"{name}.jsonl"


def read(name: str) -> list[Sample]:
    if not list_file(name).exists():
        raise RuntimeError(f"no set {name}: there is no {list_file(name)}")
    text = list_file(name).read_text(encoding="utf-8")
    return [Sample(**json.loads(line)) for line in text.splitlines()]


def folder(name: str, images: Path = IMAGES) -> Path:
    """Empty pictures lie apart: images/val is also given to camera-ml-pipeline, with its boxes."""
    return images / ("empty" if name.startswith("empty") else "val")


def fetch(name: str, images: Path = IMAGES) -> dict[int, Path]:
    """Picture number → its file. Missing and changed files are downloaded again."""
    samples, where = read(name), folder(name, images)

    def one(sample: Sample) -> tuple[int, Path]:
        coco.original(f"{name}-{sample.id}", sample.sha256, where)
        return sample.id, where / f"{sample.id:012d}.jpg"

    files = {}
    with ThreadPoolExecutor(dataset.THREADS) as pool:
        for number, path in pool.map(one, samples):
            files[number] = path
            if len(files) % 100 == 0 or len(files) == len(samples):
                print(f"\r{name}: {len(files)} of {len(samples)}", end="", flush=True)
    print()
    return files


def sample(picture: dataset.Picture, names: list[str], where: Path) -> Sample:
    """A line of the list. The picture is downloaded if it is not there yet."""
    path = where / f"{picture.id:012d}.jpg"
    if not path.exists():
        where.mkdir(parents=True, exist_ok=True)
        path.write_bytes(coco.request(coco.SOURCE.format(picture.id)))
    image = cv2.imread(str(path))
    if image is None or image.shape[:2] != (picture.height, picture.width):
        raise RuntimeError(f"{path}: not the picture that the boxes were drawn on, delete it")
    boxes = [[names[c], *box] for c, box in picture.boxes if names[c] in dataset.CLASSES]
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    return Sample(picture.id, sha256, picture.width, picture.height, boxes)


def build() -> None:
    """Writes the lists from the COCO boxes. An existing list is never overwritten."""
    if done := [name for name in SETS if list_file(name).exists()]:
        raise RuntimeError(f"{', '.join(done)}: already there. A change needs a new version")
    with zipfile.ZipFile(dataset.archive()) as z:
        annotations = json.loads(z.read("annotations/instances_val2017.json"))
    names = dataset.class_names(annotations)
    offline = dataset.suitable(annotations)
    empty = [p for p in dataset.parse(annotations) if not dataset.has_ours(p, names)]
    chosen = {
        SMOKE: dataset.pick(offline, names, SMOKE_PER_CLASS)[:SMOKE_PICTURES],
        OFFLINE: offline,
        EMPTY: dataset.shuffled(empty)[:EMPTY_PICTURES],
    }
    LISTS.mkdir(parents=True, exist_ok=True)
    for name, pictures in chosen.items():
        pictures = sorted(pictures, key=lambda p: p.id)
        with ThreadPoolExecutor(dataset.THREADS) as pool:
            samples = list(pool.map(lambda p, n=name: sample(p, names, folder(n)), pictures))
        lines = [json.dumps(asdict(s), separators=(", ", ": ")) + "\n" for s in samples]
        list_file(name).write_text("".join(lines), encoding="utf-8")


def summary(name: str) -> str:
    samples = read(name)
    count = Counter(box[0] for s in samples for box in s.boxes)
    objects = ", ".join(f"{c} {count[c]}" for c in reversed(dataset.CLASSES))
    return f"{name}: {len(samples)} pictures; objects: {objects}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Sets of pictures for checking the model")
    parser.add_argument("--build", action="store_true", help="write the lists, needs make data")
    args = parser.parse_args()
    try:
        if args.build:
            build()
        for name in SETS:
            fetch(name)
            print(summary(name))
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
