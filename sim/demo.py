"""The video chain without hardware: ``make demo``.

The program draws the TestCard screen, ``ffmpeg`` compresses it to H.264, MediaMTX serves it over
WebRTC, Chrome shows it, and the stand records the frames and reads the tags in them. Exit code 1
means that the chain does not work, then the logs and frames stay in ``out/demo``.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import signal
import sys
import traceback
from collections.abc import Sequence
from itertools import zip_longest
from pathlib import Path
from typing import NoReturn

from sim.source import FPS, Source
from sim.testcard import HEIGHT, PERIOD_MS, WIDTH
from stand.video.analyze.order import OrderCheck, check_order
from stand.video.analyze.tags import TagReading, read_jpeg
from stand.video.mediamtx import PLAYER_URL, PUBLISH_URL, MediaMTX
from stand.video.viewer.webrtc import Recording, record

MIN_SHARE = 0.95  # share of frames with a readable tag and share of numbers that reached the viewer
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
SAVE_DIR = Path(__file__).resolve().parents[1] / "out" / "demo"


def find_problems(
    readings: Sequence[TagReading | None], order: OrderCheck, seconds: float
) -> list[str]:
    """What is wrong with a recording of ``seconds`` seconds. An empty list: the chain works."""
    problems = []
    read = sum(reading is not None for reading in readings)
    if read < MIN_SHARE * len(readings) or not read:
        problems.append(f"the tag was read in less than {MIN_SHARE:.0%} of the frames")
    if order.backwards:
        problems.append("the numbers are out of order")
    # Without this a frozen picture would pass for a good one: old frames read perfectly.
    if order.seen < MIN_SHARE * seconds * 1000 / PERIOD_MS:
        problems.append(f"less than {MIN_SHARE:.0%} of the numbers reached the viewer")
    return problems


def report(
    recording: Recording, readings: Sequence[TagReading | None], order: OrderCheck, seconds: float
) -> str:
    read = sum(reading is not None for reading in readings)
    shown = round(seconds * 1000 / PERIOD_MS)
    stats = recording.stats[-1]
    lines = [
        f"frames recorded: {len(readings)}, {len(readings) / seconds:.1f} fps",
        f"tag read: {read} of {len(readings)} ({read / len(readings):.1%})",
        f"different numbers: {order.seen} (the source showed {shown}), "
        f"skipped: {order.skipped}, steps back: {order.backwards}",
        f"according to Chrome {recording.browser} (getStats): {stats['codec']}, "
        f"frames decoded {stats['framesDecoded']}, dropped {stats['framesDropped']}, "
        f"packets lost {stats['packetsLost']}, freezes {stats['freezeCount']}",
    ]
    if len(recording.stats) > 1:
        lines.append(f"WARNING: the video broke off, connections: {len(recording.stats)}")
    return "\n".join(lines)


def _show(server: MediaMTX, source: Source, seconds: float) -> Recording:
    with server, source:
        print(f"source: {WIDTH}×{HEIGHT}, {FPS} fps, a new tag every {PERIOD_MS} ms")
        print(f"recording {seconds:g} s from the player {PLAYER_URL}", flush=True)
        try:
            return record(PLAYER_URL, seconds)
        finally:  # if the source or the server went down, the reason is there, not in the browser
            source.check()
            server.check()


def _save(
    server: MediaMTX,
    source: Source,
    recording: Recording | None,
    readings: Sequence[TagReading | None],
    error: str,
) -> None:
    """Puts into ``SAVE_DIR`` whatever shows at which step the chain broke."""
    (SAVE_DIR / "frames").mkdir(parents=True)
    for name, text in {"mediamtx": server.log, "ffmpeg": source.log, "error": error}.items():
        (SAVE_DIR / f"{name}.log").write_text(text, encoding="utf-8")
    with (SAVE_DIR / "source.csv").open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["frame", "late_ms"])
        out.writerows((i, round(late * 1000)) for i, late in enumerate(source.late_s))
    if recording is None:
        return
    stats = {"browser": recording.browser, "connections": recording.stats}
    (SAVE_DIR / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    with (SAVE_DIR / "frames.csv").open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["frame", "arrived_us", "tag"])
        for i, (frame, reading) in enumerate(zip_longest(recording.frames, readings)):
            out.writerow([i, frame.arrived_us, "" if reading is None else reading.tag])
            (SAVE_DIR / "frames" / f"{i:04d}.jpg").write_bytes(frame.jpeg)


def _stop(*_: object) -> NoReturn:
    """The first signal stops the show, the next ones must not disrupt the cleanup."""
    for number in STOP_SIGNALS:
        signal.signal(number, signal.SIG_IGN)
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m sim.demo")
    parser.add_argument("--mediamtx", type=Path, required=True, help="the MediaMTX program")
    parser.add_argument("--seconds", type=float, default=10, help="how long to record")
    args = parser.parse_args(argv)
    for number in STOP_SIGNALS:
        signal.signal(number, _stop)
    shutil.rmtree(SAVE_DIR, ignore_errors=True)  # left over from the last failure
    server, source = MediaMTX(args.mediamtx), Source(PUBLISH_URL)
    recording, readings, error = None, [], ""
    try:
        recording = _show(server, source, args.seconds)
        # The frames are read when everything has stopped: otherwise reading would disturb the show.
        readings = [read_jpeg(frame.jpeg) for frame in recording.frames]
        order = check_order([reading.tag for reading in readings if reading is not None])
    except KeyboardInterrupt:
        print("\nstopped, everything is cleaned up", file=sys.stderr)
        code = 130
    except (OSError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        error = "".join(traceback.format_exception(e))
        code = 1
    else:
        print(report(recording, readings, order, args.seconds))
        problems = find_problems(readings, order, args.seconds)
        print(f"\nNOT WORKING: {'; '.join(problems)}" if problems else "\nthe chain works")
        code = 1 if problems else 0
    if code:
        _save(server, source, recording, readings, error)
        print(f"logs and frames: {SAVE_DIR}")
    return code


if __name__ == "__main__":
    sys.exit(main())
