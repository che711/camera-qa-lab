"""COCO pictures with boxes: ``train`` for fine-tuning the model, ``val`` only for checking it.

    python -m stand.detection.dataset     # the same as make data

Everything goes to ``datasets/coco`` in the YOLO format: the picture ``images/train/<number>.jpg``,
its boxes in ``labels/train/<number>.txt``. The folder is not in git: the photos belong to their
authors on Flickr.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from typing import Any

from stand.detection import coco

ROOT = Path("datasets/coco")
SITE = "http://images.cocodataset.org"
ANNOTATIONS = "annotations_trainval2017.zip"
ANNOTATIONS_SHA256 = "113a836d90195ee1f884e704da6304dfaaecff1f023f49b6ca93c4aaae470268"

CLASSES = ("cat", "dog", "car", "person")  # from rare to common: train is filled in this order
MAX_OBJECTS = 10  # the board keeps at most 10 boxes for one picture: top_k in coco_detect.cpp
TRAIN_PER_CLASS = 1000
THREADS = 16


@dataclass
class Picture:
    id: int
    width: int
    height: int
    boxes: list[tuple[int, list[float]]] = field(default_factory=list)  # class, [x, y, w, h]
    crowd: bool = False  # a crowd is marked with one box, the people in it cannot be counted


def class_names(annotations: dict[str, Any]) -> list[str]:
    """Names of the 80 classes. The place in the list is the YOLO class number."""
    return [c["name"] for c in sorted(annotations["categories"], key=lambda c: c["id"])]


def parse(annotations: dict[str, Any]) -> list[Picture]:
    """All the pictures with all their boxes, in the order of their numbers."""
    names = class_names(annotations)
    number = {c["id"]: names.index(c["name"]) for c in annotations["categories"]}
    pictures = {i["id"]: Picture(i["id"], i["width"], i["height"]) for i in annotations["images"]}
    for a in annotations["annotations"]:
        picture = pictures[a["image_id"]]
        picture.crowd |= bool(a["iscrowd"])
        if min(a["bbox"][2:]) > 0:
            picture.boxes.append((number[a["category_id"]], a["bbox"]))
    return sorted(pictures.values(), key=lambda p: p.id)


def has_ours(picture: Picture, names: list[str]) -> bool:
    return any(names[c] in CLASSES for c, _ in picture.boxes)


def suitable(annotations: dict[str, Any]) -> list[Picture]:
    """Pictures with at least one of our classes, without crowds and with at most 10 objects."""
    names = class_names(annotations)
    return [
        p
        for p in parse(annotations)
        if not p.crowd and len(p.boxes) <= MAX_OBJECTS and has_ours(p, names)
    ]


def shuffled(pictures: list[Picture]) -> list[Picture]:
    """A random order, but always the same: it depends only on the numbers of the pictures."""
    return sorted(pictures, key=lambda p: hashlib.sha256(str(p.id).encode()).digest())


def pick(pictures: list[Picture], names: list[str], per_class: int) -> list[Picture]:
    """The same number of pictures for every class. The choice is random, but always the same."""
    rest = shuffled(pictures)
    chosen: list[Picture] = []
    for name in CLASSES:
        n = names.index(name)
        chosen += [p for p in rest if any(c == n for c, _ in p.boxes)][:per_class]
        taken = {p.id for p in chosen}
        rest = [p for p in rest if p.id not in taken]
    return chosen


def label(picture: Picture) -> str:
    """Boxes in the YOLO format: class, center, width and height as fractions of the picture."""
    lines = []
    for c, (x, y, w, h) in picture.boxes:
        numbers = (
            (x + w / 2) / picture.width,
            (y + h / 2) / picture.height,
            w / picture.width,
            h / picture.height,
        )
        lines.append(" ".join([str(c), *(f"{v:.6f}" for v in numbers)]))
    return "\n".join(lines) + "\n"


def download(split: str, pictures: list[Picture], root: Path = ROOT) -> int:
    """Downloads the missing pictures and writes the boxes. Returns how many were downloaded."""
    images, labels = root / "images" / split, root / "labels" / split
    images.mkdir(parents=True, exist_ok=True)
    labels.mkdir(parents=True, exist_ok=True)

    def one(picture: Picture) -> bool:
        path = images / f"{picture.id:012d}.jpg"
        (labels / f"{picture.id:012d}.txt").write_text(label(picture))
        if path.exists():
            return False
        part = path.with_suffix(".part")  # a partial file must not pass for a complete one
        part.write_bytes(coco.request(f"{SITE}/{split}2017/{path.name}"))
        part.rename(path)
        return True

    done = new = 0
    with ThreadPoolExecutor(THREADS) as pool:
        for fresh in pool.map(one, pictures):
            done += 1
            new += fresh
            if done % 100 == 0 or done == len(pictures):
                print(f"\r{split}: {done} of {len(pictures)}", end="", flush=True)
    print()
    return new


def archive(root: Path = ROOT) -> Path:
    """The archive with the boxes, 241 MB. Downloaded once."""
    path = root / ANNOTATIONS
    if not path.exists():
        print("downloading the boxes, 241 MB")
        root.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        with (
            urllib.request.urlopen(f"{SITE}/annotations/{ANNOTATIONS}", timeout=60) as source,
            part.open("wb") as target,
        ):
            shutil.copyfileobj(source, target)
        part.rename(path)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != ANNOTATIONS_SHA256:
            raise RuntimeError(f"{path}: the checksum does not match, delete the file and retry")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Download COCO pictures with boxes")
    parser.add_argument(
        "--per-class", type=int, default=TRAIN_PER_CLASS, help="pictures per class in train"
    )
    args = parser.parse_args()
    try:
        with zipfile.ZipFile(archive()) as z:
            for split in ("val", "train"):
                annotations = json.loads(z.read(f"annotations/instances_{split}2017.json"))
                names = class_names(annotations)
                pictures = suitable(annotations)
                del annotations  # for train this is several gigabytes of memory
                if split == "train":
                    pictures = pick(pictures, names, args.per_class)
                new = download(split, pictures)
                count = Counter(names[c] for p in pictures for c, _ in p.boxes)
                objects = ", ".join(f"{name} {count[name]}" for name in CLASSES)
                print(f"{split}: {len(pictures)} pictures, {new} downloaded; objects: {objects}")
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    listed = "".join(f"  {n}: {name}\n" for n, name in enumerate(names))
    (ROOT / "data.yaml").write_text(f"train: images/train\nval: images/val\nnames:\n{listed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
