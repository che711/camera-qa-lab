"""The model on the camera: the same pictures from files, counted by the chip, next to the computer.

    python -m stand.detection.chip --dataset smoke-v1            # 50 pictures, about a minute
    python -m stand.detection.chip --dataset smoke-v1 --cores 2  # on both cores of the chip

The camera gets the picture over the network, its lens is not used. The answer holds not only the
boxes but also the raw numbers of the model, so a difference can be traced to its place:

* the input: both models must see the same picture, number for number;
* the six outputs: here is the price of the int8 model, whose numbers go in steps;
* the boxes: the computer makes them of the numbers of the chip, and they must be the same as those
  of the chip. If not, the two programs differ and not the two models.

A run is a folder in ``out/detection`` with the same files as in ``run.py``, and ``chip.json``: the
table that is printed at the end.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.request
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any, TypeVar
from urllib.error import HTTPError

import numpy as np

from stand.common.results import new_run_id, stand_commit
from stand.detection import detector, metrics, model, run, sets
from stand.detection.detector import Detection, Detector, Settings

SCENARIO = "file_chip"  # the picture from a file, the model on the camera
CHIP_FILE = "chip.json"
STAGES = ("pre", "infer", "post")
SAME_BOX = 0.5  # boxes of one class that overlap at least this much are the same object
TIMEOUT_S = 30
ATTEMPTS = 5  # a full set takes most of an hour, one lost connection must not spoil it
PAUSE_S = 5  # the camera needs time to notice that nobody waits for its answer

T, R = TypeVar("T"), TypeVar("R")


@dataclass(frozen=True)
class Tensor:
    """Whole numbers of the chip. The real value is number · step."""

    numbers: np.ndarray  # as in ONNX: 1, depth, height, width
    step: float

    @property
    def values(self) -> np.ndarray:
        return self.numbers.astype(np.float32) * np.float32(self.step)


@dataclass(frozen=True)
class Answer:
    detections: list[Detection]
    ms: dict[str, float]
    tensors: dict[str, Tensor]  # empty if raw numbers were not asked for


def parse(body: bytes) -> Answer:
    """JSON, a line break and the numbers of all the tensors; without raw numbers only JSON."""
    head, _, data = body.partition(b"\n")
    answer = json.loads(head)
    tensors, start = {}, 0
    for t in answer.get("tensors", []):
        size = int(np.prod(t["shape"]))
        numbers = np.frombuffer(data, np.int8, size, start).reshape(t["shape"])
        tensors[t["name"]] = Tensor(numbers.transpose(0, 3, 1, 2), 2.0 ** t["exponent"])
        start += size
    if start != len(data):
        raise RuntimeError(f"the camera sent {len(data)} bytes of raw numbers, expected {start}")
    found = [Detection(d["class"], d["score"], tuple(d["box"])) for d in answer["detections"]]
    return Answer(found, answer["ms"], tensors)


def ask(camera: str, image: np.ndarray, raw: bool = False, cores: int = 1) -> Answer:
    """Runs the model of the camera on a picture, RGB."""
    height, width = image.shape[:2]
    url = f"{camera}/api/detect/image?w={width}&h={height}&cores={cores}&raw={int(raw)}"
    try:
        with urllib.request.urlopen(url, image.tobytes(), timeout=TIMEOUT_S) as response:
            return parse(response.read())
    except HTTPError as e:
        raise RuntimeError(f"the camera refused: {e.code} {e.read().decode()}") from e


def ask_again(camera: str, image: np.ndarray, cores: int) -> Answer:
    """The raw numbers too. The answer to a picture is always the same, so it is safe to repeat."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return ask(camera, image, raw=True, cores=cores)
        except (OSError, HTTPException) as e:
            if attempt == ATTEMPTS:
                raise
            print(f"\nno answer, attempt {attempt} of {ATTEMPTS}: {e}")
            time.sleep(PAUSE_S)
    raise AssertionError("not reached")


def ahead(one: Callable[[T], R], items: Iterable[T]) -> Iterator[R]:
    """The results of ``one``. It works an item ahead, so the camera never waits for us."""
    with ThreadPoolExecutor(1) as pool:
        asked: deque[Future[R]] = deque()
        for item in items:
            asked.append(pool.submit(one, item))
            if len(asked) > 1:
                yield asked.popleft().result()
        if asked:
            yield asked.popleft().result()


def answers(
    camera: str, files: dict[int, Path], cores: int
) -> Iterator[tuple[int, np.ndarray, Answer]]:
    """Picture number, picture, answer."""

    def one(item: tuple[int, Path]) -> tuple[int, np.ndarray, Answer]:
        image = run.shown(item[1])
        return item[0], image, ask_again(camera, image, cores)

    return ahead(one, files.items())


def running(camera: str) -> dict[str, Any]:
    """The slot of the model that the camera runs."""
    with urllib.request.urlopen(f"{camera}/api/model", timeout=TIMEOUT_S) as response:
        now = json.load(response)
    if not now.get("running") or not now["running"]["detector"]:
        raise RuntimeError(f"no detector runs on the camera: {now.get('problem') or now}")
    return now["slots"][now["active"]]


def chip_model(slot: dict[str, Any]) -> dict[str, str]:
    """The model of the camera for run.json."""
    return {"file": f"{slot['name']}.espdl", "sha256": slot["sha256"]}


def boxes_of_numbers(answer: Answer, width: int, height: int) -> list[Detection]:
    """Boxes from the numbers of the chip, made by the program of the computer.

    Firmware 1.5.0 rounded the limit to a step of the numbers and lost objects: its boxes differ.
    """
    limits = [detector.raw_limit(Settings().score)] * len(detector.STRIDES)
    outputs = [answer.tensors[name].values for name in detector.OUTPUTS]
    return detector.boxes(outputs, limits, width, height, Settings())


def same_boxes(ours: list[Detection], theirs: list[Detection]) -> bool:
    """The scores are printed by the camera with six digits, equal ones may change places."""

    def key(d: Detection) -> tuple[Any, ...]:
        return d.name, d.box, round(d.score, 4)

    return sorted(map(key, ours)) == sorted(map(key, theirs))


def pairs(ours: list[Detection], theirs: list[Detection]) -> list[tuple[Detection, Detection]]:
    """The same objects in two answers, from the most certain one of ``ours``."""
    found, rest = [], list(theirs)
    for a in ours:
        near = [b for b in rest if b.name == a.name and metrics.iou(a.box, b.box) >= SAME_BOX]
        if near:
            best = max(near, key=lambda b: metrics.iou(a.box, b.box))
            rest.remove(best)
            found.append((a, best))
    return found


@dataclass
class Difference:
    """One output of the model over all the pictures: the chip against the computer."""

    step: float = 0.0
    count: int = 0
    total: float = 0.0  # the sum of the differences without a sign
    biggest: float = 0.0
    within: int = 0  # how many differ by no more than one step
    sums: tuple[float, ...] = (0.0,) * 5  # for the correlation

    def add(self, chip: Tensor, computer: np.ndarray) -> None:
        x, y = chip.values.astype(float).ravel(), computer.astype(float).ravel()
        apart = np.abs(x - y)
        self.step = chip.step
        self.count += x.size
        self.total += apart.sum()
        self.biggest = max(self.biggest, apart.max())
        self.within += int((apart <= chip.step).sum())
        new = (x.sum(), y.sum(), x @ x, y @ y, x @ y)
        self.sums = tuple(a + float(b) for a, b in zip(self.sums, new, strict=True))

    def summary(self) -> dict[str, float]:
        x, y, xx, yy, xy = self.sums
        n = self.count
        spread = ((n * xx - x * x) * (n * yy - y * y)) ** 0.5
        return {
            "step": self.step,
            "mean": round(self.total / n, 4),
            "biggest": round(self.biggest, 3),
            "within_a_step_pct": round(100 * self.within / n, 2),
            "correlation": round((n * xy - x * y) / spread, 5) if spread else 1.0,
        }


class Comparison:
    """The chip against the computer on the same pictures, one by one."""

    def __init__(self, computer: Detector, cores: int) -> None:
        self.computer, self.cores = computer, cores
        self.ms: list[dict[str, float]] = []
        self.other_input: list[int] = []
        self.other_boxes: list[int] = []
        self.outputs = {name: Difference() for name in detector.OUTPUTS}
        self.both = self.only_chip = self.only_computer = 0
        self.moved: list[float] = []

    def add(self, number: int, image: np.ndarray, answer: Answer) -> list[Detection]:
        """``image`` is what the model of the camera got. Returns the answer of the computer."""
        height, width = image.shape[:2]
        square = detector.fit(image, detector.place(width, height))
        given = answer.tensors["input"]
        expected = np.clip(np.rint(square / 255 / given.step), -128, 127).transpose(2, 0, 1)
        if (given.numbers[0] != expected).any():
            self.other_input.append(number)
        for name, array in zip(detector.OUTPUTS, self.computer.raw(square), strict=True):
            self.outputs[name].add(answer.tensors[name], array)
        if not same_boxes(answer.detections, boxes_of_numbers(answer, width, height)):
            self.other_boxes.append(number)
        ours = self.computer(image)
        same = pairs(ours, answer.detections)
        self.both += len(same)
        self.only_computer += len(ours) - len(same)
        self.only_chip += len(answer.detections) - len(same)
        self.moved += [chip.score - pc.score for pc, chip in same]
        self.ms.append(answer.ms)
        return ours

    def result(self) -> dict[str, Any]:
        """For chip.json and for ``table``."""
        return {
            "cores": self.cores,
            "ms": {s: round(statistics.median(m[s] for m in self.ms), 1) for s in STAGES},
            "infer_ms_max": max(m["infer"] for m in self.ms),
            "pictures_with_other_input": self.other_input,
            "pictures_with_other_boxes": self.other_boxes,
            "outputs": {name: d.summary() for name, d in self.outputs.items()},
            "boxes": {
                "both": self.both,
                "only_chip": self.only_chip,
                "only_computer": self.only_computer,
                "score_change": round(statistics.mean(self.moved), 4) if self.moved else None,
            },
        }


def compare(
    camera: str, computer: Detector, files: dict[int, Path], cores: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Lines of predictions.jsonl and the table."""
    lines, comparison = [], Comparison(computer, cores)
    with closing(answers(camera, files, cores)) as source:
        for number, image, answer in source:
            comparison.add(number, image, answer)
            height, width = image.shape[:2]
            lines.append(run.line(number, width, height, answer.detections))
            print(f"\rcamera: {len(lines)} of {len(files)}", end="", flush=True)
    print()
    return lines, comparison.result()


def table(result: dict[str, Any], pictures: int) -> str:
    ms, found = result["ms"], result["boxes"]
    other_input = len(result["pictures_with_other_input"])
    other_boxes = len(result["pictures_with_other_boxes"])
    rows = [
        f"time, ms (median): fit {ms['pre']}, model {ms['infer']}, boxes {ms['post']}; "
        f"cores: {result['cores']}",
        f"input the same as on the computer: {pictures - other_input} of {pictures} pictures",
        f"boxes the same as the computer makes of these numbers: "
        f"{pictures - other_boxes} of {pictures} pictures",
        "",
        "output   step   mean difference   biggest   within a step   correlation",
    ]
    rows += [
        f"{name:<7} {o['step']:>5} {o['mean']:>17} {o['biggest']:>9} "
        f"{o['within_a_step_pct']:>14}% {o['correlation']:>13}"
        for name, o in result["outputs"].items()
    ]
    rows += [
        "",
        f"boxes: {found['both']} found by both, {found['only_computer']} only by the computer, "
        f"{found['only_chip']} only by the chip",
    ]
    return "\n".join(rows)


def run_chip(
    camera: str, name: str, cores: int = 1, out: Path = run.RUNS, computer: Path | None = None
) -> Path:
    """``computer``: the ONNX file to compare the camera with; without it, the current model."""
    slot, path = running(camera), computer or model.fetch()
    files = sets.fetch(name)
    run_id, started = new_run_id(), time.monotonic()
    lines, result = compare(camera, Detector(path), files, cores)
    with urllib.request.urlopen(f"{camera}/api/status", timeout=TIMEOUT_S) as response:
        firmware = json.load(response)["fw"]
    conditions = {
        "run_id": run_id,
        "commit": stand_commit(),
        "scenario": SCENARIO,
        "model": chip_model(slot),
        "compared_with": run.file_model(path),
        "firmware": {"version": firmware["version"], "built": firmware["built"]},
        "dataset": run.dataset_info(name, len(files)),
        "picture": run.PICTURE,
        "settings": asdict(Settings()),
        "seconds": round(time.monotonic() - started, 1),
    }
    folder = run.save(out / f"{run_id.replace(':', '-')}_{name}_{slot['name']}", lines, conditions)
    (folder / CHIP_FILE).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{len(files)} pictures in {conditions['seconds']} s")
    print(table(result, len(files)))
    print(folder)
    return folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the model of the camera on pictures")
    parser.add_argument("--dataset", default=sets.SMOKE, help=", ".join(sets.SETS))
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--cores", type=int, choices=(1, 2), default=1)
    args = parser.parse_args(argv)
    # Here, not at the top: these modules bring the whole video part of the stand with them.
    from stand.video.boards import only_run
    from stand.video.run import resolve

    try:
        camera = resolve(args.camera)[1]
        with only_run(camera):
            run_chip(camera, args.dataset, args.cores)
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
