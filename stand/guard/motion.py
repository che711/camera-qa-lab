"""Finds motion in the recorded frames with the code of the camera and counts what it got right.

    python -m stand.guard.motion out/guard/<run>                   # the table
    python -m stand.guard.motion out/guard/<run> --failed          # which rooms were wrong
    python -m stand.guard.motion out/guard/<run> --set LEAST=6.0f  # with another limit
    python -m stand.guard.motion out/guard/<run> --noise           # how an empty room trembles
    python -m stand.guard.motion out/guard/<run>_live --every 4    # visits in real time

``motion.c`` from the camera firmware is built here with gcc and gets the frames of ``record.py``
one after another. So the code that is checked is the code that will run on the camera.

Two things are counted apart:

* **motion**: the picture has changed somewhere. A thing that moves is motion too, it goes into the
  journal;
* **alarm**: motion inside the box of a person, a car or an animal whom the model has found.

The frames of a step-by-step recording are played as if they came every half a second, about as
often as the model of the camera can look: the figure makes 15, 25 or 40 pixels of the screen in
this time.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from stand.guard import rooms

SOURCE = Path(__file__).resolve().parents[2] / "firmware" / "p4-camera" / "main"
LEARNING, WATCHING, LIGHT, DARK = range(4)  # motion_state_t
PERIOD_US = 500_000
ALARMS = {name for names in rooms.NAMES.values() for name in names}
SCORE = 0.5  # of a box
INSIDE = 4  # moving cells in the box

# The head of motion_t, and two things that only the computer needs.
SHIM = """
#include "motion.c"
#include <stddef.h>
const int motion_size = sizeof(motion_t), motion_map = offsetof(motion_t, moving);
const int motion_change = offsetof(motion_t, change), motion_tremble = offsetof(motion_t, tremble);
"""


class Head(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_int),
        ("cells", ctypes.c_int),
        *((name, ctypes.c_int) for name in ("left", "top", "right", "bottom")),
        ("light", ctypes.c_float),
        *((name, ctypes.c_int) for name in ("width", "height", "zoom", "w", "h", "across", "down")),
    ]


@cache
def library(limits: tuple[tuple[str, str], ...] = ()) -> ctypes.CDLL:
    """motion.c as a library. ``limits``: names and values to change in it."""
    code = (SOURCE / "motion.c").read_text(encoding="utf-8")
    for name, value in limits:
        code, count = re.subn(rf"(?m)^(#define {name}\s+)\S+", rf"\g<1>{value}", code)
        if count != 1:
            raise RuntimeError(f"no {name} in motion.c")
    with tempfile.TemporaryDirectory() as folder:
        place = Path(folder)
        (place / "motion.c").write_text(code, encoding="utf-8")
        (place / "shim.c").write_text(SHIM, encoding="utf-8")
        options = ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared"]
        command = ["gcc", *options, f"-I{SOURCE}", "shim.c", "-o", "motion.so", "-lm"]
        built = subprocess.run(command, cwd=place, capture_output=True, text=True)
        if built.returncode:
            raise RuntimeError(f"motion.c does not build:\n{built.stderr}")
        return ctypes.CDLL(str(place / "motion.so"))


class Motion:
    """motion_t and its functions."""

    def __init__(self, limits: tuple[tuple[str, str], ...] = ()) -> None:
        self.code = library(limits)
        self.code.motion_frame.restype = ctypes.c_bool
        size = ctypes.c_int.in_dll(self.code, "motion_size").value
        self.map_at = ctypes.c_int.in_dll(self.code, "motion_map").value
        self.change_at = ctypes.c_int.in_dll(self.code, "motion_change").value
        self.memory = ctypes.create_string_buffer(size + 8)
        self.head = Head.from_buffer(self.memory)
        self.start()

    def start(self) -> None:
        self.code.motion_start(self.memory)

    def frame(self, frame: np.ndarray, time_us: int) -> bool:
        """``frame``: RGB565, rows of ``<u2``."""
        height, width = frame.shape
        frame = np.ascontiguousarray(frame, np.uint16)
        pointer = frame.ctypes.data_as(ctypes.c_void_p)
        return self.code.motion_frame(self.memory, pointer, width, height, ctypes.c_int64(time_us))

    def inside(self, box: Iterable[float]) -> int:
        return self.code.motion_inside(self.memory, *(round(v) for v in box))

    @property
    def map(self) -> np.ndarray:
        """The cells that move."""
        h = self.head
        cells = np.frombuffer(self.memory, np.uint8, h.across * h.down, self.map_at)
        return cells.reshape(h.down, h.across) > 0

    @property
    def left(self) -> np.ndarray:
        """What is left in every cell after the room was made as bright as the frame, levels."""
        h = self.head
        changes = np.frombuffer(self.memory, np.float32, 3 * h.across * h.down, self.change_at)
        return changes[::3].reshape(h.down, h.across).copy()


def rgb565(bgr: np.ndarray) -> np.ndarray:
    b, g, r = (bgr[..., n].astype(np.uint16) for n in range(3))
    return (r >> 3) << 11 | (g >> 2) << 5 | b >> 3


# ---------- a room ----------


@dataclass
class Seen:
    """What the code said about one frame."""

    part: str
    state: int
    motion: bool
    alarm: bool
    cells: int
    light: float
    line: dict[str, Any] = field(default_factory=dict)  # from frames.jsonl, empty for the video


def read(folder: Path) -> Iterator[tuple[dict[str, Any], np.ndarray]]:
    for text in (folder / "frames.jsonl").read_text(encoding="utf-8").splitlines():
        line = json.loads(text)
        yield line, rgb565(cv2.imread(str(folder / f"{line['n']:03d}.png")))


def read_video(folder: Path) -> Iterator[tuple[dict[str, Any], np.ndarray]]:
    data = (folder / "video.mjpeg").read_bytes()
    for text in (folder / "video.jsonl").read_text(encoding="utf-8").splitlines():
        line = json.loads(text)
        jpeg = np.frombuffer(data, np.uint8, line["size"], line["at"])
        yield line, rgb565(cv2.imdecode(jpeg, cv2.IMREAD_COLOR))


def alarm(motion: Motion, boxes: list[dict[str, Any]], score: float = SCORE) -> bool:
    return any(
        b["class"] in ALARMS and b["score"] >= score and motion.inside(b["box"]) >= INSIDE
        for b in boxes
    )


def play(
    folder: Path, limits: tuple[tuple[str, str], ...] = (), period_us: int = PERIOD_US
) -> list[Seen]:
    """The whole recording of a room. The video is played between the empty room and the visit."""
    motion, now, seen = Motion(limits), 0, []

    def add(part: str, moves: bool, boxes: list[dict[str, Any]], line: dict[str, Any]) -> None:
        h = motion.head
        rings = alarm(motion, boxes)
        seen.append(Seen(part, h.state, moves, rings, h.cells, round(h.light, 2), line))

    filmed = False
    for line, frame in read(folder):
        if line["part"] == "comes" and not filmed:
            filmed, start = True, None
            for shot, picture in read_video(folder):
                start = shot["camera_us"] if start is None else start
                at = now + period_us + shot["camera_us"] - start
                add("video", motion.frame(picture, at), [], {})
            now = at
        if line.get("new_room"):
            motion.start()
        now += period_us
        add(line["part"], motion.frame(frame, now), line["boxes"], line)
    return seen


# ---------- the table ----------

CASES = {  # what happened → its parts of the recording
    "comes in": ("comes",),
    "empty room": ("empty", "video"),
    "stands still": ("still",),
    "another thing": ("thing",),
    "the light changes": ("lamp", "dim", "light"),
    "dark": ("dark",),
}
MUST_MOVE, MUST_RING = ("comes in", "another thing"), ("comes in",)


@dataclass(frozen=True)
class Room:
    visit: rooms.Visit
    seen: list[Seen]

    def case(self, name: str) -> list[Seen]:
        return [s for s in self.seen if s.part in CASES[name] and s.state != LEARNING]

    def motion(self, name: str) -> bool:
        return any(s.motion for s in self.case(name))

    def alarm(self, name: str) -> bool:
        return any(s.alarm for s in self.case(name))

    def named(self, name: str, score: float = SCORE) -> bool:
        """Did the model of the camera find anybody at all there."""
        boxes = (b for s in self.case(name) for b in s.line.get("boxes", []))
        return any(b["class"] in ALARMS and b["score"] >= score for b in boxes)


def _one(task: tuple[rooms.Visit, Path, tuple[tuple[str, str], ...], int]) -> Room:
    visit, folder, limits, period_us = task
    cv2.setNumThreads(1)
    return Room(visit, play(folder, limits, period_us))


def play_all(
    runs: list[Path], limits: tuple[tuple[str, str], ...] = (), period_us: int = PERIOD_US
) -> list[Room]:
    library(limits)  # a mistake in it must be seen once
    visits = {v.room: v for v in rooms.read()}
    folders = sorted(p.parent for run in runs for p in run.glob("*/frames.jsonl"))
    tasks = [(visits[int(f.name)], f, limits, period_us) for f in folders]
    with ProcessPoolExecutor() as pool:
        return list(pool.map(_one, tasks, chunksize=2))


def _noise(folder: Path) -> tuple[list[float], list[float]]:
    """How the picture of an empty room trembles: in frames not compressed and in the video.

    Eight frames of each kind go the same way: the room is measured on the first six, the other two
    are compared with it. Returns the middle of the cells, 99 % of them and the worst one.
    """
    raw = [frame for line, frame in read(folder) if line["part"] == "empty"]
    video = [frame for _, frame in read_video(folder)]
    jpeg = [video[k * (len(video) - 1) // (len(raw) - 1)] for k in range(len(raw))]
    both = []
    for frames in (raw, jpeg):
        motion, left = Motion(), []
        for n, frame in enumerate(frames):
            watching = motion.head.state == WATCHING
            motion.frame(frame, n * PERIOD_US)
            if watching:
                left.append(motion.left)
        both.append([float(v) for v in np.percentile(left, (50, 99, 100))])
    return both[0], both[1]


def noise(runs: list[Path]) -> str:
    folders = sorted(p.parent for run in runs for p in run.glob("*/frames.jsonl"))
    with ProcessPoolExecutor() as pool:
        found = np.array(list(pool.map(_noise, folders, chunksize=2)))  # rooms, kinds, 3 numbers
    lines = [f"{len(folders)} rooms, levels      half of cells   99 % of cells   the worst cell"]
    for k, kind in enumerate(("RGB565", "JPEG from the video")):
        usual, worst = np.median(found[:, k], axis=0), found[:, k].max(axis=0)
        cells = "".join(f"{u:>9.2f} ({w:.2f})" for u, w in zip(usual, worst, strict=True))
        lines.append(f"{kind:20}{cells}")
    return "\n".join([*lines, "the usual room, in brackets the worst one"])


def table(done: list[Room]) -> str:
    lines = [f"{'':19}{'rooms':>6}{'motion':>9}{'alarm':>9}{'model sees':>12}   must be"]
    for name in CASES:
        ours = [r for r in done if r.case(name)]
        counts = [
            sum(getattr(r, what)(name) for r in ours) for what in ("motion", "alarm", "named")
        ]
        want = f"{'motion' if name in MUST_MOVE else '-'}, {'alarm' if name in MUST_RING else '-'}"
        lines.append(f"{name:19}{len(ours):>6}{counts[0]:>9}{counts[1]:>9}{counts[2]:>12}   {want}")
    return "\n".join(lines)


def failed(done: list[Room]) -> str:
    lines = []
    for r in done:
        for name in CASES:
            for what, must in (("motion", MUST_MOVE), ("alarm", MUST_RING)):
                if r.case(name) and getattr(r, what)(name) != (name in must):
                    frames = [
                        f"{s.line.get('n', 'video')}:{s.cells}"
                        for s in r.case(name)
                        if getattr(s, what)
                    ]
                    who = r.visit.comes.who if name == "comes in" else r.visit.stands.who
                    who = f"{r.visit.thing.who} {r.visit.way}" if name == "another thing" else who
                    named = "" if r.named(name) or what == "motion" else ", the model sees nobody"
                    verb = "no" if name in must else "false"
                    lines.append(
                        f"room {r.visit.room} ({r.visit.exposure}), {name} ({who}): "
                        f"{verb} {what}{named} {' '.join(frames[:12])}"
                    )
    return "\n".join(lines)


# ---------- visits in real time ----------


@dataclass(frozen=True)
class Live:
    who: str
    exposure: str
    seconds: float  # from the first moment in sight to the last one
    motion_s: float | None  # after how long it was noticed, None: never
    alarm_s: float | None  # the frame that raised the alarm; the model answers half a second later
    false_motion: int  # frames with motion while nobody was there
    false_alarm: int  # answers of the model that would raise an alarm while nobody was there
    frames: int
    named: bool  # did the model find anybody at all while he was there


AFTER_US = 1_500_000  # motion may last so long after somebody has left
# The clocks of the boards are compared over Wi-Fi: the moment of coming is known only so well.
CLOCK_US = 100_000


def play_live(folder: Path, limits: tuple[tuple[str, str], ...] = (), every: int = 1) -> Live:
    """``every``: takes only each n-th frame of the video, as a busy camera would."""
    facts = json.loads((folder / "visit.json").read_text(encoding="utf-8"))
    times = [json.loads(x) for x in (folder / "video.jsonl").read_text("utf-8").splitlines()]
    # The clock of the computer against that of the camera; the quickest frame was the least late.
    behind = min(t["came_us"] - t["camera_us"] for t in times)
    came, left = (facts["scene"][name] - behind for name in ("entered_us", "left_us"))
    motion, answers = Motion(limits), list(facts["answers"])
    motion_us = alarm_us = None
    false_motion = false_alarm = frames = 0
    named = False
    for n, (line, frame) in enumerate(read_video(folder)):
        now = line["camera_us"]
        if n % every:
            continue
        frames += 1
        quiet = now < came - CLOCK_US or now > left + AFTER_US
        if motion.frame(frame, now):
            false_motion += quiet
            if not quiet and motion_us is None:
                motion_us = now
        # The model looks at a frame and answers later, so its boxes are for the motion of then.
        while answers and answers[0]["camera_us"] <= now:
            boxes = answers.pop(0)["boxes"]
            sees = any(b["class"] in ALARMS and b["score"] >= SCORE for b in boxes)
            named |= sees and not quiet
            if alarm(motion, boxes):
                false_alarm += quiet
                if not quiet and alarm_us is None:
                    alarm_us = now
    after = [None if t is None else max(t - came, 0) / 1e6 for t in (motion_us, alarm_us)]
    visit, seconds = facts["visit"], (left - came) / 1e6
    counts = (false_motion, false_alarm, frames)
    return Live(visit["comes"]["who"], visit["exposure"], seconds, *after, *counts, named)


def _live(task: tuple[Path, tuple[tuple[str, str], ...], int]) -> Live:
    cv2.setNumThreads(1)
    return play_live(*task)


def live_table(runs: list[Path], limits: tuple[tuple[str, str], ...], every: int) -> str:
    library(limits)
    folders = sorted(p.parent for run in runs for p in run.glob("live_*/visit.json"))
    with ProcessPoolExecutor() as pool:
        done = list(pool.map(_live, [(f, limits, every) for f in folders]))

    def after(value: float | None) -> str:
        return "never" if value is None else f"{value:.2f} s"

    lines = ["who     exposure  in sight  motion after  alarm after  false motion  false alarm"]
    lines += [
        f"{d.who:8}{d.exposure:8}{d.seconds:>7.1f} s{after(d.motion_s):>14}{after(d.alarm_s):>13}"
        f"{d.false_motion:>7} of {d.frames:<4}{d.false_alarm:>10}"
        f"{'' if d.named else '   the model sees nobody'}"
        for d in done
    ]
    seen, rung = ([getattr(d, f"{n}_s") for d in done] for n in ("motion", "alarm"))
    for name, values in (("motion", seen), ("alarm", rung)):
        good = [v for v in values if v is not None]
        if good:
            lines.append(
                f"{name}: {len(good)} of {len(done)}, after {np.median(good):.2f} s, "
                f"{max(good):.2f} s at most"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find motion in the recorded frames")
    parser.add_argument("runs", type=Path, nargs="+", help="folders of stand.guard.record")
    parser.add_argument(
        "--set", action="append", default=[], metavar="LIMIT=VALUE", help="motion.c"
    )
    parser.add_argument("--period", type=float, default=PERIOD_US / 1e6, help="seconds per frame")
    parser.add_argument("--every", type=int, default=1, help="of a video take each n-th frame")
    parser.add_argument("--noise", action="store_true", help="only how the picture trembles")
    parser.add_argument("--failed", action="store_true", help="print what was wrong")
    args = parser.parse_args(argv)
    limits = tuple(tuple(item.split("=", 1)) for item in args.set)
    try:
        if args.noise:
            print(noise(args.runs))
            return 0
        if all(any(run.glob("live_*")) for run in args.runs):
            print(live_table(args.runs, limits, args.every))
            return 0
        done = play_all(args.runs, limits, round(args.period * 1e6))
    except (OSError, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    print(table(done))
    if args.failed:
        print(failed(done))
    return 0


if __name__ == "__main__":
    sys.exit(main())
