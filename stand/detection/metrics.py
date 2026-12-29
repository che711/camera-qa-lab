"""Counts how well a model answered. It reads the saved answers, the model is not run again.

    python -m stand.detection.metrics out/detection/<run>    # one folder or several

An object is found if there is a box of the same class with IoU of at least 0.5: the common part of
the box and of the object is at least a half of all that they cover together. One box counts for one
object. The boxes choose in turn, the most certain one first, the same way as in COCO.

* recall: how many of the objects were found;
* precision: how many of the boxes found something;
* false alarms per 100 pictures: boxes on pictures that have nothing to find.

A set with objects gives recall and precision, a set without them gives false alarms. The numbers go
to the screen and to two files in the folder of the run:

* ``metrics.jsonl``: the main numbers in the common format. It has no field for the class, so recall
  and precision there are for ``DECISIVE`` classes together;
* ``details.json``: every class apart and mAP, to see where a model got better or worse.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from stand.common.results import METRICS_FILE, MetricsWriter
from stand.detection import dataset, sets
from stand.detection.run import PREDICTIONS_FILE, RUN_FILE, SCENARIO

DETAILS_FILE = "details.json"
OVERLAP = 0.5
CLASSES = tuple(reversed(dataset.CLASSES))  # person, car, dog, cat
DECISIVE = ("person", "car")  # there are too few cats and dogs to decide anything by them
MAP_OVERLAPS = np.linspace(0.5, 0.95, 10)  # mAP is an average over these

Corners = tuple[float, float, float, float]  # left, top, right, bottom


@dataclass(frozen=True)
class Object:
    name: str
    box: Corners


@dataclass(frozen=True)
class Box(Object):
    score: float


@dataclass(frozen=True)
class Picture:
    """What is in the picture and what the model saw there, both in pixels of the shown picture."""

    id: int
    objects: list[Object]
    boxes: list[Box]


@dataclass(frozen=True)
class Count:
    objects: int = 0
    boxes: int = 0
    found: int = 0

    def __add__(self, other: Count) -> Count:
        return Count(
            self.objects + other.objects, self.boxes + other.boxes, self.found + other.found
        )

    @property
    def recall_pct(self) -> float | None:
        """None: there was nothing to find."""
        return 100 * self.found / self.objects if self.objects else None

    @property
    def precision_pct(self) -> float | None:
        """None: the model found nothing at all."""
        return 100 * self.found / self.boxes if self.boxes else None


def iou(a: Corners, b: Corners) -> float:
    """Intersection over union: the common area divided by all the area covered by the two."""
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    common = width * height
    areas = [(right - left) * (bottom - top) for left, top, right, bottom in (a, b)]
    return common / (sum(areas) - common)


def match(boxes: Sequence[Box], objects: Sequence[Object], overlap: float) -> list[int | None]:
    """For every box, the number of the object that it found. The most certain box comes first.

    A box takes the object that it overlaps most, out of those that are still free.
    """
    free = set(range(len(objects)))
    found: list[int | None] = [None] * len(boxes)
    for n in sorted(range(len(boxes)), key=lambda n: -boxes[n].score):
        fits = [
            (value, m)
            for m in free
            if objects[m].name == boxes[n].name
            and (value := iou(boxes[n].box, objects[m].box)) >= overlap
        ]
        if fits:
            found[n] = max(fits)[1]
            free.remove(found[n])
    return found


def count(pictures: Iterable[Picture], names: Sequence[str]) -> Count:
    """Objects, boxes and hits of these classes in all the pictures."""
    total = Count()
    for picture in pictures:
        objects = [o for o in picture.objects if o.name in names]
        boxes = [b for b in picture.boxes if b.name in names]
        hits = [m for m in match(boxes, objects, OVERLAP) if m is not None]
        total += Count(len(objects), len(boxes), len(hits))
    return total


def average_precision(pictures: Iterable[Picture], name: str, overlap: float) -> float | None:
    """AP of one class, from 0 to 1, as COCO counts it. None: there are no such objects.

    The boxes of all the pictures are taken from the most certain one down. After every box there is
    a recall and a precision so far. AP is the average of the best precision that can still be had
    at a recall of 0, 1, 2 … 100 % or more.
    """
    total, scores, hits = 0, [], []
    for picture in pictures:
        objects = [o for o in picture.objects if o.name == name]
        boxes = sorted((b for b in picture.boxes if b.name == name), key=lambda b: -b.score)
        total += len(objects)
        scores += [b.score for b in boxes]
        hits += [m is not None for m in match(boxes, objects, overlap)]
    if not total:
        return None
    found = np.cumsum(np.array(hits, bool)[np.argsort(-np.array(scores), kind="stable")])
    precision = found / np.arange(1, len(found) + 1)
    best = np.maximum.accumulate(precision[::-1])[::-1]
    # Where each recall is first reached. If it never is, the precision there is 0.
    places = np.searchsorted(found / total, np.linspace(0, 1, 101))
    return float(np.append(best, 0)[places].mean())


def mean_average_precision(
    pictures: Sequence[Picture], names: Sequence[str] = CLASSES, overlaps: Iterable[float] = (0.5,)
) -> float | None:
    """mAP: the average AP over the classes and over the overlaps."""
    values = [average_precision(pictures, n, o) for o in overlaps for n in names]
    known = [v for v in values if v is not None]
    return float(np.mean(known)) if known else None


def picture_of(sample: sets.Sample, answer: dict[str, Any]) -> Picture:
    """A line of the set and a line of predictions.jsonl for the same picture."""
    # The list has pixels of the original file, the model saw a smaller picture.
    x_scale, y_scale = answer["width"] / sample.width, answer["height"] / sample.height
    objects = [
        Object(c, (x * x_scale, y * y_scale, (x + w) * x_scale, (y + h) * y_scale))
        for c, x, y, w, h in sample.boxes
    ]
    boxes = [
        Box(d["class"], tuple(d["box"]), d["score"])
        for d in answer["detections"]
        if d["class"] in CLASSES
    ]
    return Picture(sample.id, objects, boxes)


def find(folder: Path, dataset: str, scenario: str = SCENARIO) -> Path:
    """The run of a model on this set in this scenario, out of all its runs in ``folder``."""
    found = []
    for path in sorted(folder.glob(f"*/{RUN_FILE}")):
        conditions = json.loads(path.read_text(encoding="utf-8"))
        if (conditions["dataset"]["name"], conditions["scenario"]) == (dataset, scenario):
            found.append(path.parent)
    if len(found) != 1:
        raise RuntimeError(f"{folder}: {len(found)} runs on {dataset}, need 1 ({scenario})")
    return found[0]


def load(folder: Path) -> tuple[dict[str, Any], list[Picture]]:
    """The conditions of a run and its pictures with the right answers from the list of the set."""
    conditions = json.loads((folder / RUN_FILE).read_text(encoding="utf-8"))
    name = conditions["dataset"]["name"]
    samples = sets.read(name)
    sha256 = hashlib.sha256(sets.list_file(name).read_bytes()).hexdigest()
    if sha256 != conditions["dataset"]["sha256"]:
        raise RuntimeError(f"{folder}: made on another {name}, run the model again")
    text = (folder / PREDICTIONS_FILE).read_text(encoding="utf-8")
    answers = [json.loads(line) for line in text.splitlines()]
    if [a["id"] for a in answers] != [s.id for s in samples]:
        raise RuntimeError(f"{folder}: the pictures are not those of {name}, run the model again")
    return conditions, [picture_of(s, a) for s, a in zip(samples, answers, strict=True)]


def is_empty(pictures: Sequence[Picture]) -> bool:
    """A set without objects: only false alarms can be counted on it."""
    return not any(p.objects for p in pictures)


def rounded(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def measure(pictures: Sequence[Picture]) -> dict[str, float]:
    """The numbers for metrics.jsonl. What cannot be counted is left out."""
    if is_empty(pictures):
        alarms = count(pictures, CLASSES).boxes
        return {"false_alarms_per_100_images": round(100 * alarms / len(pictures), 2)}
    total = count(pictures, DECISIVE)
    values = {"recall_pct": total.recall_pct, "precision_pct": total.precision_pct}
    return {metric: round(value, 2) for metric, value in values.items() if value is not None}


def details(pictures: Sequence[Picture]) -> dict[str, Any]:
    """The numbers for details.json: every class apart and mAP."""
    counts = {name: count(pictures, [name]) for name in CLASSES}
    if is_empty(pictures):
        per_100 = 100 / len(pictures)
        return {
            "classes": {
                name: {
                    "boxes": c.boxes,
                    "false_alarms_per_100_images": round(c.boxes * per_100, 2),
                }
                for name, c in counts.items()
            }
        }
    return {
        "classes": {
            name: {
                **asdict(c),
                "recall_pct": rounded(c.recall_pct),
                "precision_pct": rounded(c.precision_pct),
            }
            for name, c in counts.items()
        },
        "map_50": rounded(mean_average_precision(pictures), 4),
        "map_50_95": rounded(mean_average_precision(pictures, overlaps=MAP_OVERLAPS), 4),
    }


def version(conditions: dict[str, Any]) -> str:
    """The model of a run: two different models may have the same file name."""
    model = conditions["model"]
    return f"{Path(model['file']).stem}-{model['sha256'][:7]}"


def save(folder: Path) -> tuple[dict[str, Any], list[Picture], dict[str, Any]]:
    """Counts a run and writes both files. The new numbers replace the old ones."""
    conditions, pictures = load(folder)
    path = folder / METRICS_FILE
    path.unlink(missing_ok=True)
    with MetricsWriter(
        path, component="detection", version=version(conditions), run_id=conditions["run_id"]
    ) as writer:
        for metric, value in measure(pictures).items():
            writer.write(conditions["scenario"], metric, value)
    numbers = details(pictures)
    (folder / DETAILS_FILE).write_text(json.dumps(numbers, indent=2) + "\n", encoding="utf-8")
    return conditions, pictures, numbers


def table(pictures: Sequence[Picture], numbers: dict[str, Any]) -> str:
    """The numbers from ``details`` for the screen."""

    def share(value: float | None) -> str:
        return "—" if value is None else f"{value:.1f} %"

    if is_empty(pictures):
        rows = [(name, row["boxes"]) for name, row in numbers["classes"].items()]
        rows.append(("all", sum(boxes for _, boxes in rows)))
        lines = [f"{'':12}{'false boxes':>12}{'per 100 pictures':>18}"]
        lines += [f"{n:12}{boxes:12}{100 * boxes / len(pictures):18.1f}" for n, boxes in rows]
        return "\n".join(lines)
    titles = ("objects", "found", "missed", "boxes", "false", "recall", "precision")
    lines = [" " * 12 + "".join(f"{t:>10}" for t in titles)]
    for names in [*([n] for n in CLASSES), DECISIVE]:
        c = count(pictures, names)
        whole = (c.objects, c.found, c.objects - c.found, c.boxes, c.boxes - c.found)
        lines.append(
            f"{' + '.join(names):12}"
            + "".join(f"{n:10}" for n in whole)
            + f"{share(c.recall_pct):>10}{share(c.precision_pct):>10}"
        )
    half, strict = numbers["map_50"], numbers["map_50_95"]
    lines.append(f"mAP of the four classes: {half:.4f} at IoU 0.5, {strict:.4f} at IoU 0.5–0.95")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Count how well a model answered")
    parser.add_argument("runs", nargs="+", type=Path, help="folders from out/detection")
    args = parser.parse_args(argv)
    try:
        for folder in args.runs:
            conditions, pictures, numbers = save(folder)
            name, file = conditions["dataset"]["name"], conditions["model"]["file"]
            print(f"{name}, {len(pictures)} pictures, {file}\n{table(pictures, numbers)}")
            print(f"{folder / METRICS_FILE}, {DETAILS_FILE}\n")
    except (OSError, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
