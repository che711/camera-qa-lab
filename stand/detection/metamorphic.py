"""Small changes of a picture must not change the answer of the model.

    python -m stand.detection.metamorphic                    # the model of the camera, a minute
    python -m stand.detection.metamorphic --model new.onnx   # another one

A dog in a mirror is still a dog. So the model looks at the usual picture and at the same one
mirrored, a bit darker, a bit brighter and a bit shifted, and the answers are compared with each
other. The right answer is not needed (such tests are called metamorphic), any pictures will do.

A box is lost if one of the two answers has it with a certainty of at least ``sure``, and the other
one has no box of the same class with IoU of at least 0.5 there, not even an uncertain one. Boxes
that come and go near the limit of 0.25 do not count: a model may well be in doubt about them.

The changes and the limits are in ``scenarios/detection/conditions.yaml``. The exit code is 0 if the
model is within all of them. The release decision (``stand.detection.gate``) makes the same check: a
model that is over a limit is not released.

A folder in ``out/metamorphic`` has all the answers, ``metrics.jsonl`` and ``lost.jsonl``: every
lost box, to look at the pictures.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

from stand.common.results import METRICS_FILE, MetricsWriter, new_run_id
from stand.detection import changes, metrics, model, run
from stand.detection.metrics import OVERLAP, Box, Picture

RUNS = Path("out/metamorphic")
LOST_FILE = "lost.jsonl"


@dataclass(frozen=True)
class Check:
    name: str
    sure: int  # certain boxes in both answers together
    lost: list[dict[str, Any]]
    limit: float  # %

    @property
    def lost_pct(self) -> float:
        """A model that is not certain of a single box never changes its mind, but that is not a
        reason to release it: all is lost."""
        return 100 * len(self.lost) / self.sure if self.sure else 100.0

    @property
    def passed(self) -> bool:
        return self.lost_pct <= self.limit


def lost(boxes: Sequence[Box], others: Sequence[Box], sure: float) -> list[Box]:
    """The certain ``boxes`` that have no pair among all the ``others``."""
    pairs = metrics.match(boxes, others, OVERLAP)
    return [b for b, pair in zip(boxes, pairs, strict=True) if pair is None and b.score >= sure]


def compare(
    name: str, usual: Sequence[Picture], changed: Sequence[Picture], sure: float, limit: float
) -> Check:
    total, found = 0, []
    for before, after in zip(usual, changed, strict=True):
        for seen, boxes, others in (
            ("usual", before.boxes, after.boxes),
            (name, after.boxes, before.boxes),
        ):
            total += sum(b.score >= sure for b in boxes)
            found += [
                {
                    "change": name,
                    "id": before.id,
                    "only_in": seen,
                    "class": b.name,
                    "score": b.score,
                    "box": list(b.box),
                }
                for b in lost(boxes, others, sure)
            ]
    return Check(name, total, found, limit)


def check(folder: Path, plan: changes.Plan) -> list[Check]:
    """Compares the saved answers of a model. Adds the numbers to ``metrics.jsonl`` there and writes
    the lost boxes."""
    conditions, usual = metrics.load(metrics.find(folder, plan.dataset))
    checks = []
    for change, limit in plan.metamorphic:
        _, changed = metrics.load(metrics.find(folder, plan.dataset, run.scenario(change)))
        checks.append(compare(change.name, usual, changed, plan.sure, limit))
    with MetricsWriter(
        folder / METRICS_FILE,
        component="detection",
        version=metrics.version(conditions),
        run_id=conditions["run_id"],
    ) as writer:
        for c in checks:
            writer.write(f"{run.SCENARIO}_{c.name}", "lost_boxes_pct", round(c.lost_pct, 2))
    text = "".join(json.dumps(line) + "\n" for c in checks for line in c.lost)
    (folder / LOST_FILE).write_text(text, encoding="utf-8")
    return checks


def table(checks: Sequence[Check]) -> str:
    lines = [f"{'':10}{'certain boxes':>15}{'lost':>7}{'lost, %':>10}{'limit, %':>10}"]
    lines += [
        f"{c.name:10}{c.sure:15}{len(c.lost):7}{c.lost_pct:10.2f}{c.limit:10.2f}"
        f"  {'PASS' if c.passed else 'FAIL'}"
        for c in checks
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that small changes keep the answer")
    parser.add_argument("--model", type=Path, help="ONNX file; without it, the one on the camera")
    args = parser.parse_args(argv)
    out = RUNS / new_run_id().replace(":", "-")
    try:
        path, plan = args.model or model.fetch(), changes.read()
        for change in (None, *(c for c, _ in plan.metamorphic)):
            run.run(path, plan.dataset, out, change)
        checks = check(out, plan)
    except (OSError, HTTPException, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(f"\n{table(checks)}\n{out / LOST_FILE}")
    return 0 if all(c.passed for c in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
