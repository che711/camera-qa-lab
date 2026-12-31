"""Sets of pictures that the model is checked on: lists with versions and checksums.

    python -m stand.detection.sets             # download the pictures of all the sets
    python -m stand.detection.sets --build     # write the lists that are missing; needs make data

* ``smoke-v1``: 50 pictures out of ``offline-v1``, a quick check that everything works;
* ``offline-v1``: all the suitable pictures of COCO val2017, the release decision is made on them;
* ``empty-v1``: 1000 pictures without people, cars, cats and dogs, for counting false alarms;
* ``hil-v1``: 600 pictures out of ``offline-v1`` for the hardware: the camera shoots them from the
  screen of the TestCard, and that is too slow for the whole ``offline-v1``.

A list is ``scenarios/detection/<set>.jsonl``, one line per picture. The boxes are in pixels of the
original file: class, left, top, width, height::

    {"id": 139, "sha256": "…", "width": 640, "height": 426,
     "boxes": [["person", 412.8, 157.61, 53.05, 138.01]]}

A finished list never changes. Any correction is a new version, ``offline-v2``: results on
different versions cannot be compared.

The photos belong to their authors, so ``scenarios/detection/photos.csv`` holds the license and the
source of every picture of all the sets. It is apart from the lists: a new field in a list would be
a new version. ``license`` is a number from COCO, see ``LICENSES``, ``flickr`` is the number of the
photo on Flickr.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

import cv2

from stand.detection import coco, dataset

LISTS = Path(__file__).resolve().parents[2] / "scenarios" / "detection"
IMAGES = dataset.ROOT / "images"
SMOKE, OFFLINE, EMPTY, HIL = "smoke-v1", "offline-v1", "empty-v1", "hil-v1"
SETS = (SMOKE, OFFLINE, EMPTY, HIL)

SMOKE_PICTURES = 50
SMOKE_PER_CLASS = 13  # four classes, 52 pictures: the last two are dropped
EMPTY_PICTURES = 1000
HIL_PICTURES = 600

CREATIVE_COMMONS = "https://creativecommons.org/licenses/{}/2.0/"
FLICKR = "https://www.flickr.com/photo.gne?id={}"  # leads to the page with the author
# The number of a license in COCO → its name and its text.
LICENSES = {
    n: (f"CC {name.upper()} 2.0", CREATIVE_COMMONS.format(name))
    for n, name in enumerate(("by-nc-sa", "by-nc", "by-nc-nd", "by", "by-sa", "by-nd"), 1)
}
LICENSES[7] = ("no known copyright restrictions", "https://www.flickr.com/commons/usage/")


@dataclass(frozen=True)
class Sample:
    """One picture of a set and what is in it."""

    id: int
    sha256: str
    width: int
    height: int
    boxes: list[list[str | float]]  # class, left, top, width, height


@dataclass(frozen=True)
class Source:
    """Whose photo it is and what may be done with it."""

    license: str
    terms: str  # the text of the license
    page: str  # the photo on Flickr. The author may have removed it since then


def list_file(name: str) -> Path:
    return LISTS / f"{name}.jsonl"


def photos_file() -> Path:
    return LISTS / "photos.csv"


def read(name: str) -> list[Sample]:
    if not list_file(name).exists():
        raise RuntimeError(f"no set {name}: there is no {list_file(name)}")
    text = list_file(name).read_text(encoding="utf-8")
    return [Sample(**json.loads(line)) for line in text.splitlines()]


def sources() -> dict[int, Source]:
    """Picture number → its license and source, for the pictures of all the sets."""
    with photos_file().open(encoding="utf-8", newline="") as f:
        return {
            int(row["id"]): Source(*LICENSES[int(row["license"])], FLICKR.format(row["flickr"]))
            for row in csv.DictReader(f)
        }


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


def for_hardware(
    offline: list[dataset.Picture], annotations: dict[str, Any]
) -> list[dataset.Picture]:
    """The pictures of the first shootings, 26 and 27 December 2026: those can be compared too.

    They were chosen before the other sets, so the random order is not that of ``shuffled``.
    """
    place = {image["id"]: n for n, image in enumerate(annotations["images"])}
    mixed = sorted(offline, key=lambda p: place[p.id])
    random.Random(1).shuffle(mixed)
    return mixed[:HIL_PICTURES]


def write_photos(annotations: dict[str, Any]) -> None:
    """The license and the source of every picture of all the sets."""
    images = {image["id"]: image for image in annotations["images"]}
    with photos_file().open("w", encoding="utf-8", newline="") as f:
        table = csv.writer(f, lineterminator="\n")
        table.writerow(("id", "license", "flickr"))
        for number in sorted({s.id for name in SETS for s in read(name)}):
            image = images[number]
            # http://farm4.staticflickr.com/3576/3383381911_9d6d5b63a1_z.jpg: only the file, without
            # the author. The page of the photo is found by the first number in its name.
            flickr = image["flickr_url"].rsplit("/", 1)[1].split("_")[0]
            table.writerow((number, image["license"], flickr))


def build() -> None:
    """Writes the missing lists from the COCO boxes. An existing list is never overwritten.

    ``photos.csv`` is written anew every time, so that the pictures of a new list get there too.
    """
    missing = [name for name in SETS if not list_file(name).exists()]
    if not missing and photos_file().exists():
        raise RuntimeError(f"{', '.join(SETS)}: already there. A change needs a new version")
    with zipfile.ZipFile(dataset.archive()) as z:
        annotations = json.loads(z.read("annotations/instances_val2017.json"))
    names = dataset.class_names(annotations)
    offline = dataset.suitable(annotations)
    empty = [p for p in dataset.parse(annotations) if not dataset.has_ours(p, names)]
    chosen = {
        SMOKE: dataset.pick(offline, names, SMOKE_PER_CLASS)[:SMOKE_PICTURES],
        OFFLINE: offline,
        EMPTY: dataset.shuffled(empty)[:EMPTY_PICTURES],
        HIL: for_hardware(offline, annotations),
    }
    LISTS.mkdir(parents=True, exist_ok=True)
    for name in missing:
        pictures = sorted(chosen[name], key=lambda p: p.id)
        with ThreadPoolExecutor(dataset.THREADS) as pool:
            samples = list(pool.map(lambda p, n=name: sample(p, names, folder(n)), pictures))
        lines = [json.dumps(asdict(s), separators=(", ", ": ")) + "\n" for s in samples]
        list_file(name).write_text("".join(lines), encoding="utf-8")
    write_photos(annotations)


def summary(name: str) -> str:
    samples = read(name)
    count = Counter(box[0] for s in samples for box in s.boxes)
    objects = ", ".join(f"{c} {count[c]}" for c in reversed(dataset.CLASSES))
    return f"{name}: {len(samples)} pictures; objects: {objects}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Sets of pictures for checking the model")
    parser.add_argument(
        "--build", action="store_true", help="write the missing lists, needs make data"
    )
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
