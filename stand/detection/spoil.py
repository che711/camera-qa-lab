"""Checks the stand itself: gives it models that are spoiled on purpose, it has to stop them.

A stand that lets everything through looks the same as a stand with a good model on it.

    python -m stand.detection.spoil                       # all the cases, about 8 minutes
    python -m stand.detection.spoil --only wrong_classes  # one case

A spoiled model is the current one with one more operation inside the ``.onnx`` file. For the stand
it is a candidate like any other: it is run, counted and judged by the same code. The current model
as its own candidate must pass, and not once but every time, ``--times``.

A run is a folder in ``out/spoiled``: for every case the answers and ``decision.json``. The exit
code is 0 if every decision is the expected one.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path

import numpy as np
import onnx
from onnx import helper, numpy_helper

from stand.common.results import new_run_id
from stand.detection import detector, gate, model
from stand.detection.gate import BLOCK, PASS

RUNS = Path("out/spoiled")
SAME = "same"
TIMES = 10


def rename(graph: onnx.GraphProto, old: str, new: str) -> None:
    """Other name for what one operation gives to the next ones."""
    for node in graph.node:
        node.input[:] = [new if name == old else name for name in node.input]
        node.output[:] = [new if name == old else name for name in node.output]


def add_after_input(
    graph: onnx.GraphProto, operation: str, constant: np.ndarray, **options
) -> None:
    """The picture goes through one more operation before the model sees it."""
    outside = graph.input[0].name
    inside = f"{outside}_spoiled"
    rename(graph, outside, inside)
    graph.initializer.append(numpy_helper.from_array(constant, "spoil"))
    graph.node.insert(0, helper.make_node(operation, [outside, "spoil"], [inside], **options))


def add_before_scores(
    graph: onnx.GraphProto, operation: str, constant: np.ndarray, **options
) -> None:
    """The scores of the classes go through one more operation, the boxes stay as they are."""
    graph.initializer.append(numpy_helper.from_array(constant, "spoil"))
    for outside in (name for name in detector.OUTPUTS if name.startswith("score")):
        inside = f"{outside}_good"
        rename(graph, outside, inside)
        graph.node.append(helper.make_node(operation, [inside, "spoil"], [outside], **options))


def not_divided(graph: onnx.GraphProto) -> None:
    add_after_input(graph, "Mul", np.float32(255))


def red_and_blue(graph: onnx.GraphProto) -> None:
    add_after_input(graph, "Gather", np.array([2, 1, 0]), axis=1)


def wrong_classes(graph: onnx.GraphProto) -> None:
    """The score of every class goes to the next one: a person becomes a bicycle."""
    add_before_scores(graph, "Gather", np.roll(np.arange(len(detector.NAMES)), 1), axis=1)


def repeats(graph: onnx.GraphProto) -> None:
    """In every second cell of a grid, as on a chessboard, the box is one cell wider to the right.

    Neighbour cells see the same object. Usually their boxes are almost equal, and only the most
    certain one stays. Now they differ too much to be a repeat, so one object gets several boxes.
    """
    # A side is the likelihood of 0, 1 … 15 cells. The place n takes the number of the place n − 1.
    places = np.arange(4 * detector.STEPS).reshape(4, detector.STEPS)
    places[2, 1:] = places[2, :-1].copy()
    graph.initializer.append(numpy_helper.from_array(places.reshape(-1), "spoil"))
    for n, stride in enumerate(detector.STRIDES):
        cells = np.indices([detector.INPUT // stride] * 2).sum(axis=0) % 2 == 1
        graph.initializer.append(numpy_helper.from_array(cells[None, None], f"spoil{n}"))
        outside, inside, wider = f"box{n}", f"box{n}_good", f"box{n}_wider"
        rename(graph, outside, inside)
        graph.node.append(helper.make_node("Gather", [inside, "spoil"], [wider], axis=1))
        graph.node.append(helper.make_node("Where", [f"spoil{n}", wider, inside], [outside]))


def threshold(score: float) -> Callable[[onnx.GraphProto], None]:
    """The model behaves as if the limit of certainty were ``score``.

    The limit itself is not in the file. Instead all the certainties are moved, so that the boxes
    with a certainty above ``score``, and only they, get over the usual limit.
    """

    def raw(share: float) -> float:
        return math.log(share / (1 - share))

    move = np.float32(raw(detector.Settings().score) - raw(score))
    return lambda graph: add_before_scores(graph, "Add", move)


@dataclass(frozen=True)
class Case:
    title: str
    spoil: Callable[[onnx.GraphProto], None]
    expected: str | None  # None: a weak fault, the decision is only written down


CASES = {
    "not_divided": Case("the input is not divided by 255", not_divided, BLOCK),
    "wrong_classes": Case("the numbers of the classes are shifted by one", wrong_classes, BLOCK),
    "threshold_060": Case("certainty limit 0.6 instead of 0.25", threshold(0.6), BLOCK),
    "threshold_010": Case("certainty limit 0.1 instead of 0.25", threshold(0.1), BLOCK),
    "repeats": Case("several boxes around one object", repeats, BLOCK),
    "red_and_blue": Case("red and blue are swapped", red_and_blue, None),
}


def spoiled(good: Path, name: str, folder: Path) -> Path:
    """Writes the spoiled model to ``folder``."""
    network = onnx.load(good)
    CASES[name].spoil(network.graph)
    onnx.checker.check_model(network)
    path = folder / f"{name}.onnx"
    folder.mkdir(parents=True, exist_ok=True)
    onnx.save(network, path)
    return path


def check(names: list[str], times: int) -> list[tuple[str, dict, bool]]:
    """Judges every case. Returns its title, the decision and whether it is the expected one."""
    rules, good = gate.read(), model.fetch(model.CURRENT)
    folder = RUNS / new_run_id().replace(":", "-")
    current = folder / model.CURRENT
    gate.ask(good, rules, current)
    cases = []
    for name in names:
        if name == SAME:
            title = "the current model against itself"
            cases += [(f"{title}, {n}", f"{SAME}_{n}", good, PASS) for n in range(1, times + 1)]
        else:
            path = spoiled(good, name, folder / "models")
            cases.append((CASES[name].title, name, path, CASES[name].expected))
    results = []
    for title, name, path, expected in cases:
        gate.ask(path, rules, folder / name)
        folders = {model.CURRENT: current, model.CANDIDATE: folder / name}
        decision = gate.judge(folders, rules, folder / name)
        results.append((title, decision, expected in (None, decision["decision"])))
    print(f"\n{folder}")
    return results


def table(results: list[tuple[str, dict, bool]]) -> str:
    """The change by every rule. The rule that stopped the model is marked with a star."""
    names = [c["rule"] for c in results[0][1]["checks"]]
    lines = [" " * 44 + "".join(f"{name:>14}" for name in names) + "  decision"]
    for title, decision, right in results:
        changes = [
            f"{'' if c['decision'] == PASS else '* '}{c['change']:+.2f}" for c in decision["checks"]
        ]
        verdict = decision["decision"] + ("" if right else "  — NOT WHAT WAS EXPECTED")
        lines.append(f"{title:44}" + "".join(f"{c:>14}" for c in changes) + f"  {verdict}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Give the stand models spoiled on purpose")
    parser.add_argument("--only", choices=[*CASES, SAME], help="one case instead of all")
    parser.add_argument(
        "--times", type=int, default=TIMES, help="how many times the current model is its own rival"
    )
    args = parser.parse_args(argv)
    try:
        results = check([args.only] if args.only else [*CASES, SAME], args.times)
    except (OSError, HTTPException, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(table(results))
    return 0 if all(right for _, _, right in results) else 1


if __name__ == "__main__":
    sys.exit(main())
