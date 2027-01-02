"""Decides whether the candidate may replace the current model, on the camera itself.

    make model-chip      # the pictures from files, about 20 minutes
    make model-camera    # the TestCard shows them, the camera shoots them, about 40 minutes
    python -m stand.detection.hil chip --candidate new.espdl --onnx new.onnx    # another file
    python -m stand.detection.hil camera --saved out/hil/<run>    # decide again, without the boards

``make model-pc`` checks the .onnx file on the computer. The camera runs another file, .espdl: the
same model squeezed to int8. It may be spoiled while it is squeezed, and only the chip shows that.

Both files, from field ``chip`` in ``models.yaml``, work on the camera in turn on the same pictures.
The candidate goes to the slot that is not active, over the network. Its answers are compared with
those of the current model by the rules for the camera from ``gate.yaml``, in the same way as in
``gate.py``: the recall and the precision. Only PASS gives the exit code 0.

Afterwards the camera is as before, whatever happens: the same model is active, and the other slot
has what it had. The candidate is not left active after PASS either, to release it is up to you.

A run is a folder in ``out/hil`` with the same files as in ``out/gate``.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

from stand.common import login
from stand.common.results import METRICS_FILE, new_run_id
from stand.detection import camera as lens
from stand.detection import chip, gate, history, model, page
from stand.detection.gate import Rule
from stand.video.camera import TEST_MODEL, Camera, model_path, update_password

RUNS = Path("out/hil")
CHIP, CAMERA = "chip", "camera"
SCENARIOS = {CHIP: chip.SCENARIO, CAMERA: lens.ON_CHIP}


@dataclass(frozen=True)
class Boards:
    camera: Camera
    password: str
    testcard: str | None = None  # needed only for pictures through the lens


@dataclass(frozen=True)
class File:
    """A model for the camera."""

    path: Path
    answer: str | None = None  # to the test picture; the camera refuses a model with another one
    onnx: Path | None = None  # the same model for the computer, None: the current one


def listed(role: str) -> File:
    """The model from models.yaml."""
    path, answer = model.fetch_chip(role)
    return File(path, answer, model.fetch(role))


def known(sha256: str) -> Path | None:
    """A model that is in the camera may be found on this computer: the camera does not give it."""
    files = [TEST_MODEL, *sorted(model.FOLDER.glob("*/*.espdl"))]
    same = (f for f in files if f.exists() and hashlib.sha256(f.read_bytes()).hexdigest() == sha256)
    return next(same, None)


def upload(boards: Boards, slot: int, name: str, file: File) -> None:
    data = file.path.read_bytes()
    path = model_path(slot, name, data, file.answer)
    code, answer = boards.camera.upload_model(path, data, boards.password)
    if code != 200:
        raise RuntimeError(f"the camera did not take {file.path}: {answer.get('error', code)}")


def activate(camera: Camera, slot: int) -> dict[str, Any]:
    code, answer = camera.activate(slot)
    if code != 200:
        raise RuntimeError(f"the camera refused to run model_{slot}: {answer.get('error', code)}")
    return answer


@contextmanager
def slots(boards: Boards) -> Iterator[Callable[[File | None], dict[str, Any]]]:
    """Gives a function that starts a model on the camera, None: the current one.

    The current model must be active already and stays in its slot, so it is always there to go back
    to. The other models go to the second slot, one after another.
    """
    camera, before = boards.camera, boards.camera.models()
    active = before["active"]
    expected = model.fetch_chip(model.CURRENT)[0]
    sha256 = hashlib.sha256(expected.read_bytes()).hexdigest()
    if active is None or not before["running"] or before["slots"][active]["sha256"] != sha256:
        name = before["slots"][active]["name"] if active is not None else "nothing"
        raise RuntimeError(
            f"the camera runs {name}, and the current model in {model.LIST.name} is "
            f"{expected.name} {sha256[:7]}: upload and activate it first, see README.md"
        )
    spare = 1 - active
    kept = before["slots"][spare]
    copy = known(kept["sha256"]) if kept else None
    if kept and not copy:
        raise RuntimeError(
            f"slot {spare} holds the model {kept['name']}, and there is no copy of it in "
            f"{model.FOLDER}: put the file there, otherwise it would be lost"
        )

    def start(file: File | None) -> dict[str, Any]:
        if file is None:
            return activate(camera, active)
        activate(camera, active)  # a slot can be written only while it is not active
        print(f"\n{file.path.name} → slot {spare}", flush=True)
        upload(boards, spare, file.path.stem, file)
        return activate(camera, spare)

    try:
        yield start
    finally:
        try:
            activate(camera, active)
            now = camera.models()["slots"][spare]
            if kept and copy and (not now or now["sha256"] != kept["sha256"]):
                upload(boards, spare, kept["name"], File(copy, kept["answer"]))
        except (OSError, HTTPException, RuntimeError) as e:
            # Not an error of the run: its answers are saved and must not be lost.
            print(f"WARNING: the models of the camera were not put back: {e}", file=sys.stderr)
            address = f"{camera.url}/api/model/activate?slot={active}"
            print(f"do it yourself, curl asks for WEB_PASSWORD: curl -u camera -X POST '{address}'")


def measure(way: str, boards: Boards, dataset: str, folder: Path, onnx: Path | None) -> None:
    """The active model on the whole set, by the way ``chip`` or ``camera``."""
    print(f"\n{folder.name}, {dataset}")
    if way == CHIP:
        chip.run_chip(boards.camera.url, dataset, out=folder, computer=onnx)
    else:
        assert boards.testcard
        lens.run_camera(boards.camera.url, boards.testcard, dataset, out=folder, computer=onnx)


def ask(way: str, boards: Boards, rules: Sequence[Rule], folder: Path, onnx: Path | None) -> None:
    for dataset in dict.fromkeys(rule.dataset for rule in rules):
        measure(way, boards, dataset, folder, onnx)


def judge(way: str, folders: dict[str, Path], rules: Sequence[Rule], out: Path) -> dict[str, Any]:
    """The decision by the saved answers, it is written to ``decision.json``."""
    for folder in folders.values():  # with --saved the numbers are already there
        (folder / METRICS_FILE).unlink(missing_ok=True)
    return gate.judge(folders, rules, out, scenario=SCENARIOS[way])


def compare(way: str, boards: Boards, rules: Sequence[Rule], candidate: File, folder: Path) -> str:
    """Runs both models. Returns the answer of the candidate to the test picture."""
    current = listed(model.CURRENT)
    with slots(boards) as start:
        answer = start(candidate)["running"]["answer"]  # first: a wrong file is seen at once
        ask(way, boards, rules, folder / model.CANDIDATE, candidate.onnx)
        start(None)
        ask(way, boards, rules, folder / model.CURRENT, current.onnx)
    return answer


@contextmanager
def connected(way: str, camera: str, testcard: str, firmware: Path) -> Iterator[Boards]:
    """Both boards, nobody else uses the camera, and its guard is off."""
    # Here, not at the top: these modules bring the whole video part of the stand with them.
    from stand.video.boards import guard_off, only_run
    from stand.video.pattern.testcard import open_measure
    from stand.video.run import find_camera, resolve, wait_no_viewers

    password, url = update_password(firmware), find_camera(camera, firmware)
    screen = resolve(testcard)[1] if way == CAMERA else None
    with only_run(url), guard_off(Camera(url)):
        wait_no_viewers(url)
        try:
            yield Boards(Camera(url), password, screen)
        finally:
            if screen:
                open_measure(screen)  # not a still picture: it would leave a trace on the screen


def add_boards(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("way", choices=SCENARIOS, help="pictures from files or through the lens")
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    parser.add_argument(
        "--firmware", type=Path, default=login.PROJECT, help="its main/secrets.h has the passwords"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decide on the camera whether to release a model")
    add_boards(parser)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--candidate", type=Path, help=".espdl file instead of the listed one")
    source.add_argument("--saved", type=Path, help="folder from out/hil: decide by its answers")
    parser.add_argument("--onnx", type=Path, help="the same model as --candidate for the computer")
    args = parser.parse_args(argv)
    if args.onnx and not args.candidate:
        parser.error("--onnx needs --candidate")
    try:
        rules = gate.read(where=gate.CAMERA)
        folder = args.saved or RUNS / f"{new_run_id().replace(':', '-')}_{args.way}"
        tables = []
        if not args.saved:
            candidate = listed(model.CANDIDATE)
            if args.candidate:
                candidate = File(args.candidate, onnx=args.onnx)
            with connected(args.way, args.camera, args.testcard, args.firmware) as boards:
                answer = compare(args.way, boards, rules, candidate, folder)
            if not candidate.answer:
                tables.append(f"answer of the candidate for {model.LIST.name}\n  {answer}")
        folders = {role: folder / role for role in model.ROLES}
        decision = judge(args.way, folders, rules, folder)
    except (OSError, HTTPException, RuntimeError, ValueError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    text = gate.report(decision, tables)
    (folder / gate.REPORT_FILE).write_text(text + "\n", encoding="utf-8")
    print(f"\n{text}\n{folder / gate.REPORT_FILE}")
    print(page.write(decision, folders, folder))  # last: the answer must not depend on it
    print(history.after(folder))
    return 0 if decision["decision"] == gate.PASS else 1


if __name__ == "__main__":
    sys.exit(main())
