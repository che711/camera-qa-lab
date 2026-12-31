"""Where the quality is lost: the four measurements of one model side by side.

    python -m stand.detection.losses out/detection/<run> out/detection/<run> …

The same pictures go four ways, and the ways differ only in one thing at a time:

                          model on the computer    model on the camera
    picture from a file   A  file_pc               B  file_chip
    through the lens      C  camera_pc             D  camera_chip

* A → B: the price of the int8 model;
* A → C: the price of the screen, the lens and the light;
* A → D: all together, so the model works on the device.

Give the folders of all the four runs in any order: A is from ``run.py``, B from ``chip.py``, C and
D from ``camera.py``. Better give two runs of ``camera.py`` in a row: no two shots are the same, so
the table is counted over both, and the stand is checked too. The recall of the two runs may differ
by 2 points at most. If it differs more, repair the stand first, its numbers cannot be trusted.

Every change has an interval, counted as in ``gate.py``: on other pictures it would be a bit
different. If zero is inside, the change may be a matter of chance.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from stand.detection import camera, changes, chip, conditions, gate, metrics, run
from stand.detection.metrics import DECISIVE, Picture

LETTERS = {run.SCENARIO: "A", chip.SCENARIO: "B", camera.ON_PC: "C", camera.ON_CHIP: "D"}
CHANGES = (
    ("A", "B", "int8 model"),
    ("A", "C", "screen and lens"),
    ("A", "D", "all together"),
    ("B", "D", "screen and lens, int8 model"),
    ("C", "D", "int8 model behind the lens"),
)
CONFIDENCE = 0.95
MAX_REPEAT_PP = 2.0  # two runs in a row, percentage points of recall


@dataclass(frozen=True)
class Measurement:
    facts: dict[str, Any]  # run.json
    pictures: list[Picture]


@dataclass(frozen=True)
class Change:
    value: float
    low: float
    high: float

    def __str__(self) -> str:
        return f"{self.value:+.1f} [{self.low:+.1f}, {self.high:+.1f}]"


def parts(runs: Sequence[Measurement], metric: str) -> np.ndarray:
    """As ``gate.parts``: a column is one picture, all its shots together."""
    each = [[metrics.count([p], DECISIVE) for p in m.pictures] for m in runs]
    return np.sum([gate.parts(metric, counts) for counts in each], axis=0)


def value(runs: Sequence[Measurement], metric: str) -> float:
    return gate.value(parts(runs, metric).sum(axis=1))


def change(before: Sequence[Measurement], after: Sequence[Measurement], metric: str) -> Change:
    """Percentage points, with the interval."""
    old, new = parts(before, metric), parts(after, metric)
    apart = gate.value(new.sum(axis=1)) - gate.value(old.sum(axis=1))
    return Change(apart, *gate.interval(old, new, CONFIDENCE))


def load(folders: Sequence[Path], save: bool = True) -> dict[str, list[Measurement]]:
    """Letter → its runs in the given order.

    With ``save`` every folder also gets its ``metrics.jsonl``. The runs in ``results/`` have it
    already, with the commit of their day, and must stay as they are.
    """
    found: dict[str, list[Measurement]] = {letter: [] for letter in LETTERS.values()}
    for folder in folders:
        facts, pictures = metrics.save(folder)[:2] if save else metrics.load(folder)
        if facts["scenario"] not in LETTERS:
            raise RuntimeError(f"{folder}: {facts['scenario']} is not one of {', '.join(LETTERS)}")
        found[LETTERS[facts["scenario"]]].append(Measurement(facts, pictures))
    if missing := [f"{x} ({name})" for name, x in LETTERS.items() if not found[x]]:
        raise RuntimeError(f"no run for {', '.join(missing)}")
    everything = [m for runs in found.values() for m in runs]
    if len({m.facts["dataset"]["name"] for m in everything}) > 1:
        raise RuntimeError("the runs are on different sets of pictures")
    for one, other in (("A", "C"), ("B", "D")):
        if len({m.facts["model"]["sha256"] for m in found[one] + found[other]}) > 1:
            raise RuntimeError(f"{one} and {other} are of different models")
    first, *others = found["C"] + found["D"]
    for m in others:
        for what in ("camera", "testcard"):
            if (now := m.facts[what]) != (then := first.facts[what]):
                raise RuntimeError(f"runs with different settings: {then} and {now}")
    return found


def table(found: dict[str, list[Measurement]]) -> str:
    """The four numbers, what every change costs and which objects are lost."""
    objects = metrics.count(found["A"][0].pictures, DECISIVE).objects
    facts = found["A"][0].facts["dataset"]
    lines = [
        f"{facts['name']}, {facts['pictures']} pictures, {' + '.join(DECISIVE)}: {objects} objects",
        "",
        f"{'recall / precision':22}{'computer':>18}{'camera':>18}",
    ]
    for title, letters in (("picture from a file", "AB"), ("through the lens", "CD")):
        cells = [
            f"{x}  {value(found[x], gate.RECALL):.1f} / {value(found[x], gate.PRECISION):.1f}"
            for x in letters
        ]
        lines.append(f"{title:22}" + "".join(f"{cell:>18}" for cell in cells))
    lines += ["", f"{'change, points':36}{'recall':>22}{'precision':>22}"]
    for before, after, reason in CHANGES:
        values = [change(found[before], found[after], m) for m in (gate.RECALL, gate.PRECISION)]
        title = f"{before} → {after}  {reason}"
        lines.append(f"{title:36}" + "".join(f"{v!s:>22}" for v in values))
    plan = changes.read()
    sizes = {
        x: conditions.by_size([p for m in runs for p in m.pictures], plan)
        for x, runs in found.items()
    }
    lines += ["", f"{'recall by size':22}" + "".join(f"{s:>10}" for s in conditions.SIZES)]
    counts = [sizes["A"][s].objects // len(found["A"]) for s in conditions.SIZES]
    lines.append(f"{'objects':22}" + "".join(f"{n:>10}" for n in counts))
    for x in found:
        shares = [sizes[x][s].recall_pct for s in conditions.SIZES]
        lines.append(f"{x:22}" + "".join(f"{'—' if v is None else f'{v:.1f}':>10}" for v in shares))
    return "\n".join(lines)


def repeated(found: dict[str, list[Measurement]]) -> tuple[bool, str]:
    """Do runs in a row give the same recall, and the lines for the screen."""
    lines, good = [f"runs in a row, recall, limit {MAX_REPEAT_PP:g} points"], True
    for x in "CD":
        recalls = [value([m], gate.RECALL) for m in found[x]]
        apart = max(recalls) - min(recalls)
        good &= apart <= MAX_REPEAT_PP
        lines.append(f"{x}  {', '.join(f'{r:.1f}' for r in recalls)}: {apart:.1f} apart")
    lines.append("OK" if good else "FAIL: repair the stand first, its numbers cannot be trusted")
    return good, "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Where the model loses quality")
    parser.add_argument("runs", nargs="+", type=Path, help="folders from out/detection")
    args = parser.parse_args(argv)
    try:
        found = load(args.runs)
        print(table(found))
        if min(len(found["C"]), len(found["D"])) < 2:
            print("\nno second run of the camera: whether the stand repeats itself is not checked")
            return 0
        good, text = repeated(found)
        print(f"\n{text}")
    except (OSError, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
