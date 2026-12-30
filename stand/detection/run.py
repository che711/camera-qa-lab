"""Runs a model on a set of pictures and saves its answers. Nothing is counted here.

    python -m stand.detection.run --dataset smoke-v1                      # the model of the camera
    python -m stand.detection.run --dataset offline-v1 --model new.onnx   # another one

The model gets the picture that the TestCard shows, not the original from COCO. A run is a folder in
``out/detection`` with two files:

* ``predictions.jsonl``: a line per picture, with all the boxes of all 80 classes. ``box`` is left,
  top, right, bottom in pixels of the shown picture, its size is ``width`` and ``height``::

    {"id": 53529, "width": 320, "height": 213,
     "detections": [{"class": "dog", "score": 0.91, "box": [89, 125, 158, 173]}]}

* ``run.json``: the conditions: the checksum of the model, the set, the thresholds, the versions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from http.client import HTTPException
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import onnxruntime as ort

from stand.common.results import new_run_id, stand_commit
from stand.detection import coco, dataset, model, sets
from stand.detection.changes import Change
from stand.detection.detector import Detection, Detector

RUNS = Path("out/detection")
PREDICTIONS_FILE = "predictions.jsonl"
RUN_FILE = "run.json"
SCENARIO = "file_pc"  # the picture from a file, the model on the computer
PICTURE = {"fits_into": list(coco.VIEW), "jpeg_quality": coco.JPEG_QUALITY}


def scenario(change: Change | None = None) -> str:
    return f"{SCENARIO}_{change.name}" if change else SCENARIO


def decoded(jpeg: bytes) -> np.ndarray:
    """RGB, height × width × 3."""
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def shown(path: Path) -> np.ndarray:
    """The picture as the TestCard shows it, RGB."""
    return decoded(coco.for_screen(path.read_bytes()))


def line(number: int, width: int, height: int, found: list[Detection]) -> dict[str, Any]:
    """One line of predictions.jsonl."""
    return {
        "id": number,
        "width": width,
        "height": height,
        "detections": [
            {"class": d.name, "score": round(d.score, 6), "box": list(d.box)} for d in found
        ],
    }


def file_model(path: Path) -> dict[str, str]:
    """The model of the computer for run.json."""
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def dataset_info(name: str, pictures: int) -> dict[str, Any]:
    sha256 = hashlib.sha256(sets.list_file(name).read_bytes()).hexdigest()
    return {"name": name, "sha256": sha256, "pictures": pictures}


def save(folder: Path, lines: list[dict[str, Any]], conditions: dict[str, Any]) -> Path:
    folder.mkdir(parents=True)
    text = "".join(json.dumps(line) + "\n" for line in lines)
    (folder / PREDICTIONS_FILE).write_text(text, encoding="utf-8")
    (folder / RUN_FILE).write_text(json.dumps(conditions, indent=2) + "\n", encoding="utf-8")
    return folder


def predict(
    detector: Detector, files: dict[int, Path], change: Change | None = None
) -> list[dict[str, Any]]:
    """Lines of predictions.jsonl in the order of the set.

    With ``change`` the model sees the changed pictures, the boxes are still those of the usual one.
    """

    def one(item: tuple[int, Path]) -> dict[str, Any]:
        number, path = item
        image = shown(path)
        height, width = image.shape[:2]
        found = detector(change.apply(image, number) if change else image)
        if change:
            found = [replace(d, box=change.back(d.box, width, height)) for d in found]
        return line(number, width, height, found)

    lines = []
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        for answer in pool.map(one, files.items()):
            lines.append(answer)
            if len(lines) % 100 == 0 or len(lines) == len(files):
                print(f"\rmodel: {len(lines)} of {len(files)}", end="", flush=True)
    print()
    return lines


def cpu() -> str:
    """The processor: the last digits of the answers may depend on it."""
    try:
        text = Path("/proc/cpuinfo").read_text()
    except OSError:
        return platform.machine()
    names = [line.split(":", 1)[1].strip() for line in text.splitlines() if "model name" in line]
    return names[0] if names else platform.machine()


def run(path: Path, name: str, out: Path = RUNS, change: Change | None = None) -> Path:
    """Runs the model on the set, with ``change`` on changed pictures. Returns the run folder."""
    detector = Detector(path)
    files = sets.fetch(name)
    run_id = new_run_id()
    started = time.monotonic()
    lines = predict(detector, files, change)
    conditions = {
        "run_id": run_id,
        "commit": stand_commit(),
        "scenario": scenario(change),
        "model": file_model(path),
        "dataset": dataset_info(name, len(files)),
        "picture": PICTURE,
        **({"change": {"name": change.change, **change.values}} if change else {}),
        "settings": asdict(detector.settings),
        "software": {
            "onnxruntime": ort.__version__,
            "opencv": cv2.__version__,
            "numpy": np.__version__,
        },
        "cpu": cpu(),
        "seconds": round(time.monotonic() - started, 1),
    }
    ending = f"_{change.name}" if change else ""
    folder = save(out / f"{run_id.replace(':', '-')}_{name}_{path.stem}{ending}", lines, conditions)
    count = Counter(d["class"] for line in lines for d in line["detections"])
    ours = ", ".join(f"{c} {count[c]}" for c in reversed(dataset.CLASSES))
    print(f"{len(lines)} pictures in {conditions['seconds']} s; found: {ours}")
    print(folder)
    return folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a model on a set of pictures")
    parser.add_argument("--dataset", required=True, help=", ".join(sets.SETS))
    parser.add_argument("--model", type=Path, help="ONNX file; without it, the one on the camera")
    args = parser.parse_args(argv)
    try:
        run(args.model or model.fetch(), args.dataset)
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
