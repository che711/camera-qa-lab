"""The other way: the video goes over the network, the model on the computer looks for people in it.

    python -m stand.events.computer                    # the last run that has video
    python -m stand.events.computer out/events/<run>   # this one

Needs no boards. ``stand.events.run`` with a viewer has recorded the video together with the events
of the camera, so both ways are compared on the same people, at the same time and on the same
network. The video does not suffer from the search of the camera: 34 frames per second with it and
without it.

The computer is imitated. It takes the frames one by one in the order in which they came, and the
answer is ready after the time that the model takes on this computer, measured at the start. The
rule is the one of the camera: a person has appeared if one frame is certain enough, and has gone
after two frames in a row without a person.

Who is to blame for a missed person:

* the network, if not one frame with the person has come: the camera sends only fresh frames, so
  what it shot without a connection never comes. Or if the frames are so rare that there were not
  two empty ones between two people, and the second person was taken for the first;
* the model, if the frames have come and it has found nobody in them.

A person at the end of a recording is not judged if the video ends before they are gone: their
frames may have been still on the way.

The delay has two parts here as well: from the person on the screen to the shot of the frame that
decided (the camera), and from there to the answer of the model (the network). It may be below zero:
the picture is drawn bit by bit, and the person may be found in it before it is whole.

Writes to the folder ``computer`` inside the run folder:

* ``metrics.jsonl``: the numbers, ``<profile>_computer``;
* ``run.json``: the model, its speed, how many people were not judged;
* ``visits_<profile>.csv``: every visit;
* ``frames_<profile>.csv``: how certain the model is of a person in every frame: enough to try
  another rule without the model.
"""

from __future__ import annotations

import argparse
import csv
import json
import mmap
import os
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from http.client import HTTPException
from pathlib import Path
from statistics import median
from typing import Any

from stand.common.netem import Profile, load_profiles
from stand.common.results import METRICS_FILE, MetricsWriter
from stand.detection import metrics, model
from stand.detection.detector import Detector
from stand.detection.run import cpu, decoded, file_model
from stand.events.receiver import Clock, Event, Moment
from stand.events.run import (
    HEADER,
    RUNS,
    Watched,
    details,
    read_visits,
    report,
    row,
    write_metrics,
    write_visits,
)
from stand.events.score import Outcome, Score, Visit, score
from stand.video.run import CLEAN, CLEAN_AFTER, INCOMPLETE

FOLDER = "computer"
SPEED_FRAMES = 100
# The times in the files of the run are already those of the computer.
SAME = Clock(Moment(0, 0, 0), Moment(1, 0, 0))


@dataclass(frozen=True)
class Frame:
    seq: int
    frame_us: int  # when it was taken
    arrived_us: int
    score: float  # how certain the model is of the most certain person


def read_video(folder: Path, name: str, detector: Detector, wanted: str) -> list[Frame]:
    """Every frame of the recording with the answer of the model."""
    with (folder / f"video_{name}.csv").open(newline="", encoding="utf-8") as f:
        rows = [{key: int(value) for key, value in line.items()} for line in csv.DictReader(f)]
    with (
        (folder / f"video_{name}.mjpeg").open("rb") as f,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data,
        ThreadPoolExecutor(os.cpu_count()) as pool,
    ):

        def one(line: dict[str, int]) -> Frame:
            jpeg = data[line["offset"] : line["offset"] + line["bytes"]]
            found = certain(detector, jpeg, wanted)
            return Frame(line["seq"], line["frame_us"], line["arrived_us"], found)

        return list(pool.map(one, rows))


def certain(detector: Detector, jpeg: bytes, wanted: str) -> float:
    return max((d.score for d in detector(decoded(jpeg)) if d.name == wanted), default=0.0)


def speed_us(folder: Path, name: str, detector: Detector, wanted: str) -> int:
    """How long one frame takes when the computer has nothing else to do."""
    took = []
    with (
        (folder / f"video_{name}.csv").open(newline="", encoding="utf-8") as f,
        (folder / f"video_{name}.mjpeg").open("rb") as data,
    ):
        for _, line in zip(range(SPEED_FRAMES), csv.DictReader(f), strict=False):
            jpeg = data.read(int(line["bytes"]))
            start = time.perf_counter()
            certain(detector, jpeg, wanted)
            took.append(time.perf_counter() - start)
    return round(median(took) * 1e6)


def find(
    frames: Sequence[Frame], rule: Mapping[str, Any], model_us: int
) -> tuple[list[Event], dict[int, int]]:
    """The events as the computer would report them, and when: number → time."""
    events: list[Event] = []
    ready: dict[int, int] = {}
    free, person, empty = 0, False, 0
    for frame in frames:
        free = max(free, frame.arrived_us) + model_us
        seen = frame.score >= rule["score"]
        empty = 0 if seen else empty + 1
        if seen != person and (seen or empty >= rule["gone_after"]):
            person = seen
            n = len(events) + 1
            events.append(Event(n, seen, frame.score, frame.frame_us, frame.frame_us))
            ready[n] = free
    return events, ready


def blame(visit: Visit, frames: Sequence[Frame], limit: float) -> str:
    """For a person without an event."""
    scores = [f.score for f in frames if visit.drawn_us <= f.frame_us <= visit.gone_us]
    return "model" if scores and max(scores) < limit else "network"


def judge(
    visits: Sequence[Visit], frames: Sequence[Frame], rule: Mapping[str, Any], model_us: int
) -> tuple[Watched, int]:
    """Also returns how many visits at the end were not judged."""
    last = max((f.frame_us for f in frames), default=0)
    whole = [v for v in visits if v.gone_us <= last]
    if len(whole) < len(visits):
        end = visits[len(whole)].sent_us
        frames = [f for f in frames if f.frame_us < end]
    events, ready = find(frames, rule, model_us)
    result = score(whole, events, ready, SAME)
    outcomes: list[Outcome] = [
        o if o.event else replace(o, at_fault=blame(o.visit, frames, rule["score"]))
        for o in result.outcomes
    ]
    result = Score(outcomes, result.false, result.repeated)
    return Watched(result, events, ready, 0, SAME, {}), len(visits) - len(whole)


def write_frames(path: Path, frames: Sequence[Frame]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["seq", "frame_us", "arrived_us", "score"])
        out.writerows([x.seq, x.frame_us, x.arrived_us, f"{x.score:.3f}"] for x in frames)


def recordings(folder: Path) -> list[str]:
    """The profiles that were recorded with video, in the order of the run."""
    try:
        done = json.loads((folder / "run.json").read_text(encoding="utf-8"))["recordings"]
    except (OSError, ValueError, KeyError) as e:
        raise RuntimeError(f"{folder}: not a finished run of stand.events.run: {e!r}") from e
    names = [name.removesuffix("_viewer") for name in done if name.endswith("_viewer")]
    return [name for name in names if (folder / f"video_{name}_viewer.csv").exists()]


def last_run() -> Path:
    for folder in sorted(RUNS.glob("*/"), reverse=True):
        if not folder.name.endswith(INCOMPLETE) and recordings(folder):
            return folder
    raise RuntimeError(f"{RUNS}: no run with video, make one: stand.events.run --viewer yes")


def run(folder: Path) -> Path:
    names = recordings(folder)
    if not names:
        raise RuntimeError(f"{folder}: no video in it, the run was made without a viewer")
    known: dict[str, Profile] = {
        CLEAN.name: CLEAN,
        **load_profiles(),
        CLEAN_AFTER.name: CLEAN_AFTER,
    }
    facts = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    rule, path = facts["rule"], model.fetch()
    detector = Detector(path)
    model_us = speed_us(folder, f"{names[0]}_viewer", detector, rule["class"])
    conditions = {
        "model": file_model(path),
        "rule": rule,
        "cpu": cpu(),
        "model_ms": model_us / 1000,
    }
    version = f"{metrics.version(conditions)}+p4-camera-{facts['firmware']['version']}"
    print(f"{folder.name}: {version}, {model_us / 1000:.0f} ms per frame\n\n{HEADER}", flush=True)

    done = folder / FOLDER
    out = done.with_name(FOLDER + INCOMPLETE)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    not_judged: dict[str, int] = {}
    with MetricsWriter(
        out / METRICS_FILE, component="detection", version=version, run_id=facts["run_id"]
    ) as writer:
        for name in names:
            profile = known[name]
            for camera in (name, f"{name}_viewer"):
                if (file := folder / f"visits_{camera}.csv").exists():
                    outcomes = read_visits(file)
                    print("\n".join([row(camera, outcomes), *details(profile, outcomes)]))
            frames = read_video(folder, f"{name}_viewer", detector, rule["class"])
            watched, left = judge([o.visit for o in outcomes], frames, rule, model_us)
            write_frames(out / f"frames_{name}.csv", frames)
            write_visits(out / f"visits_{name}.csv", watched)
            write_metrics(writer, f"{name}_computer", profile, watched)
            print(report(f"{name}_computer", profile, watched))
            if left:
                not_judged[name] = left
                print(f"  not judged: {left}, the video ends before they are gone")
            print(flush=True)
    text = json.dumps(conditions | {"not_judged": not_judged}, indent=2) + "\n"
    (out / "run.json").write_text(text, encoding="utf-8")
    shutil.rmtree(done, ignore_errors=True)
    out.rename(done)
    print(f"results: {done}")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stand.events.computer")
    parser.add_argument("folder", nargs="?", type=Path, help="run folder; by default the last one")
    args = parser.parse_args(argv)
    try:
        run(args.folder or last_run())
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
