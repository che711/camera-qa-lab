"""Checks the stand itself on the camera: spoiled .espdl models, it has to stop them.

    python -m stand.detection.spoil_chip chip                         # all the cases, 70 minutes
    python -m stand.detection.spoil_chip camera --only threshold_060  # through the lens, 40 minutes
    python -m stand.detection.spoil_chip chip --current out/hil/<run>/current    # 10 minutes less

``spoil.py`` does the same on the computer: it puts one more operation into the .onnx file. In an
.espdl file the operations are already laid out for the chip, so here the weights are changed: the
result is the same as with one more operation, and the file keeps its size.

The spoiled files have no reference answer: with one the camera itself would refuse to run them. So
a model that was spoiled on purpose looks like any new one, and only its answers give it away.

The good model has to answer first. If ``make model-chip`` or ``make model-camera`` has just been
run, its answers are there already: give them as ``--current``.

A run is a folder in ``out/spoiled_chip``. The exit code is 0 if every decision is the expected one.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from http.client import HTTPException
from pathlib import Path

import numpy as np

from stand.common.results import new_run_id
from stand.detection import chip, detector, gate, hil, metrics, model
from stand.detection.espdl import LANES, Network
from stand.detection.gate import BLOCK, PASS
from stand.detection.hil import File
from stand.detection.spoil import SAME, Case, table

RUNS = Path("out/spoiled_chip")
INPUT = "images"
SCORES = tuple(name for name in detector.OUTPUTS if name.startswith("score"))
TIMES_64 = 6  # 2^6


def too_bright(network: Network) -> None:
    """The first layer takes the picture 64 times brighter: almost every number hits the ceiling.

    Not 255 times, as without the division: the shift that the chip makes after this layer would be
    below zero for some of the channels, and nobody has checked what it does then.
    """
    first = network.conv_with_input(INPUT)
    first.weight_exponents[:] += TIMES_64
    first.bias_exponents[:] += TIMES_64
    first.bias[:] = np.rint(first.bias / 2**TIMES_64)  # the bias itself must not grow


def red_and_blue(network: Network) -> None:
    first = network.conv_with_input(INPUT)
    first.weights[:] = first.weights[:, :, :, ::-1].copy()


def wrong_classes(network: Network) -> None:
    """The score of every class goes to the next one: a person becomes a bicycle."""
    for name in SCORES:
        last = network.conv_with_output(name)
        blocks, *kernel, lanes = last.weights.shape
        flat = np.moveaxis(last.weights, 0, -2).reshape(*kernel, blocks * lanes)
        moved = np.roll(flat, 1, axis=-1).reshape(*kernel, blocks, LANES)
        last.weights[:] = np.moveaxis(moved, -2, 0)
        for array in (last.weight_exponents, last.bias, last.bias_exponents):
            array[:] = np.roll(array, 1)


def threshold(score: float) -> Callable[[Network], None]:
    """As if the limit of certainty were ``score``, see ``spoil.threshold``."""
    move = float(detector.raw_limit(detector.Settings().score) - detector.raw_limit(score))

    def spoil(network: Network) -> None:
        for name in SCORES:
            last = network.conv_with_output(name)
            last.bias[:] += np.rint(move / np.exp2(last.bias_exponents)).astype(np.int32)

    return spoil


CASES = {
    "too_bright": Case("the input is 64 times too big", too_bright, BLOCK),
    "wrong_classes": Case("the numbers of the classes are shifted by one", wrong_classes, BLOCK),
    "threshold_060": Case("certainty limit 0.6 instead of 0.25", threshold(0.6), BLOCK),
    "threshold_010": Case("certainty limit 0.1 instead of 0.25", threshold(0.1), BLOCK),
    "red_and_blue": Case("red and blue are swapped", red_and_blue, None),
}


def spoiled(good: Path, name: str, folder: Path) -> Path:
    """Writes the spoiled model to ``folder``."""
    network = Network(good.read_bytes())
    CASES[name].spoil(network)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.espdl"
    path.write_bytes(network.data)
    return path


def check_saved(way: str, boards: hil.Boards, rules: list[gate.Rule], folder: Path) -> None:
    """The answers in ``folder`` must be of the current model on the firmware that is there now."""
    active = chip.chip_model(chip.running(boards.camera.url))
    now = boards.camera.status()["fw"]
    for rule in rules:
        facts = metrics.load(metrics.find(folder, rule.dataset, hil.SCENARIOS[way]))[0]
        if facts["model"] != active:
            raise RuntimeError(f"{folder}: answers of another model, {facts['model']['file']}")
        if any(now[name] != value for name, value in facts["firmware"].items()):
            raise RuntimeError(f"{folder}: made on firmware {facts['firmware']}")


def check(
    way: str, boards: hil.Boards, names: list[str], saved: Path | None = None
) -> list[tuple[str, dict, bool]]:
    """As ``spoil.check``: the title of every case, the decision, whether it is the expected one.

    ``saved``: answers of the current model from an earlier run, instead of asking it again.
    """
    rules, good = gate.read(where=gate.CAMERA), hil.listed(model.CURRENT)
    folder = RUNS / f"{new_run_id().replace(':', '-')}_{way}"
    current, results = saved or folder / model.CURRENT, []
    print(folder)
    with hil.slots(boards) as start:
        start(None)
        if saved:
            check_saved(way, boards, rules, saved)
        else:
            hil.ask(way, boards, rules, current, good.onnx)
        for name in names:
            title, expected = "the current model against itself", PASS
            path = good.path
            if name != SAME:
                title, expected = CASES[name].title, CASES[name].expected
                path = spoiled(good.path, name, folder / "models")
            start(File(path))
            hil.ask(way, boards, rules, folder / name, good.onnx)
            folders = {model.CURRENT: current, model.CANDIDATE: folder / name}
            decision = hil.judge(way, folders, rules, folder / name)
            results.append((title, decision, expected in (None, decision["decision"])))
            print(f"\n{table(results)}", flush=True)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Give the camera models spoiled on purpose")
    hil.add_boards(parser)
    parser.add_argument(
        "--only", action="append", choices=[*CASES, SAME], help="one case; may be repeated"
    )
    parser.add_argument(
        "--current", type=Path, metavar="DIR", help="answers of the good model from out/hil"
    )
    args = parser.parse_args(argv)
    try:
        with hil.connected(args.way, args.camera, args.testcard, args.firmware) as boards:
            results = check(args.way, boards, args.only or [*CASES, SAME], args.current)
    except (OSError, HTTPException, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0 if all(right for _, _, right in results) else 1


if __name__ == "__main__":
    sys.exit(main())
