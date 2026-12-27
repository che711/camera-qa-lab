"""Картинки COCO с рамками: ``train`` для дообучения модели, ``val`` только для проверки.

    python -m stand.detection.dataset     # то же, что make data

Всё ложится в ``datasets/coco`` в формате YOLO: картинка ``images/train/<номер>.jpg``, её рамки —
в ``labels/train/<номер>.txt``. В git папка не попадает: фотографии принадлежат авторам с Flickr.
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

CLASSES = ("cat", "dog", "car", "person")  # от редких к частым: в таком порядке набирается train
MAX_OBJECTS = 10  # больше плата на одной картинке не найдёт: tz-ml-qa.md, раздел 3
TRAIN_PER_CLASS = 1000
THREADS = 16


@dataclass
class Picture:
    id: int
    width: int
    height: int
    boxes: list[tuple[int, list[float]]] = field(default_factory=list)  # класс, [x, y, w, h]
    crowd: bool = False  # толпа отмечена одной рамкой, людей в ней не сосчитать


def class_names(annotations: dict[str, Any]) -> list[str]:
    """Названия 80 классов. Место в списке — номер класса у YOLO."""
    return [c["name"] for c in sorted(annotations["categories"], key=lambda c: c["id"])]


def suitable(annotations: dict[str, Any]) -> list[Picture]:
    """Картинки, где есть хотя бы один наш класс, нет толпы и не больше 10 объектов."""
    names = class_names(annotations)
    number = {c["id"]: names.index(c["name"]) for c in annotations["categories"]}
    ours = {names.index(name) for name in CLASSES}
    pictures = {i["id"]: Picture(i["id"], i["width"], i["height"]) for i in annotations["images"]}
    for a in annotations["annotations"]:
        picture = pictures[a["image_id"]]
        picture.crowd |= bool(a["iscrowd"])
        if min(a["bbox"][2:]) > 0:
            picture.boxes.append((number[a["category_id"]], a["bbox"]))
    return [
        p
        for p in sorted(pictures.values(), key=lambda p: p.id)
        if not p.crowd and len(p.boxes) <= MAX_OBJECTS and ours & {c for c, _ in p.boxes}
    ]


def pick(pictures: list[Picture], names: list[str], per_class: int) -> list[Picture]:
    """Поровну картинок на каждый класс. Выбор случайный, но всегда один и тот же."""
    rest = sorted(pictures, key=lambda p: hashlib.sha256(str(p.id).encode()).digest())
    chosen: list[Picture] = []
    for name in CLASSES:
        n = names.index(name)
        chosen += [p for p in rest if any(c == n for c, _ in p.boxes)][:per_class]
        taken = {p.id for p in chosen}
        rest = [p for p in rest if p.id not in taken]
    return chosen


def label(picture: Picture) -> str:
    """Рамки в формате YOLO: класс, середина, ширина и высота в долях картинки."""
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
    """Скачивает недостающие картинки и записывает рамки. Возвращает, сколько скачано."""
    images, labels = root / "images" / split, root / "labels" / split
    images.mkdir(parents=True, exist_ok=True)
    labels.mkdir(parents=True, exist_ok=True)

    def one(picture: Picture) -> bool:
        path = images / f"{picture.id:012d}.jpg"
        (labels / f"{picture.id:012d}.txt").write_text(label(picture))
        if path.exists():
            return False
        part = path.with_suffix(".part")  # оборвётся — недокачанный файл не примут за готовый
        part.write_bytes(coco.request(f"{SITE}/{split}2017/{path.name}"))
        part.rename(path)
        return True

    done = new = 0
    with ThreadPoolExecutor(THREADS) as pool:
        for fresh in pool.map(one, pictures):
            done += 1
            new += fresh
            if done % 100 == 0 or done == len(pictures):
                print(f"\r{split}: {done} из {len(pictures)}", end="", flush=True)
    print()
    return new


def archive(root: Path = ROOT) -> Path:
    """Архив с рамками, 241 МБ. Скачивается один раз."""
    path = root / ANNOTATIONS
    if not path.exists():
        print("скачиваю рамки, 241 МБ")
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
            raise RuntimeError(f"{path}: сумма не сошлась, удалите файл и запустите ещё раз")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Скачать картинки COCO с рамками")
    parser.add_argument(
        "--per-class", type=int, default=TRAIN_PER_CLASS, help="картинок на класс в train"
    )
    args = parser.parse_args()
    try:
        with zipfile.ZipFile(archive()) as z:
            for split in ("val", "train"):
                annotations = json.loads(z.read(f"annotations/instances_{split}2017.json"))
                names = class_names(annotations)
                pictures = suitable(annotations)
                del annotations  # у train это несколько гигабайт памяти
                if split == "train":
                    pictures = pick(pictures, names, args.per_class)
                new = download(split, pictures)
                count = Counter(names[c] for p in pictures for c, _ in p.boxes)
                objects = ", ".join(f"{name} {count[name]}" for name in CLASSES)
                print(f"{split}: картинок {len(pictures)}, скачано {new}; объектов: {objects}")
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"не получилось: {e}", file=sys.stderr)
        return 1
    listed = "".join(f"  {n}: {name}\n" for n, name in enumerate(names))
    (ROOT / "data.yaml").write_text(f"train: images/train\nval: images/val\nnames:\n{listed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
