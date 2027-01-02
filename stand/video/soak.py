"""A long run of the camera with a good network: ``python -m stand.video.soak``, an hour by default.

Slow memory leaks and rare hangs do not show up in the 5 minutes of ``make hil``. The stand watches
the video like a usual viewer, with the same settings as ``make hil``, and asks the camera for its
status every 10 seconds.

The run fails (exit code 1) if the camera restarted, if the video broke off or if the camera loses
more than 20 KB of memory per hour. The freezes are only counted, there is no limit for them yet.

Needs both boards and the camera page closed. Does not need ``sudo``: the network is not touched.

The run folder, ``out/soak/<start time>``:

* ``minutes.csv``: the video and the camera minute by minute, written during the run;
* ``status.csv``: every answer of the camera, without the name of the network and addresses;
* ``pauses.csv``: every freeze, when it began and how long it was;
* ``summary.json``: the whole run in a few numbers.
"""

from __future__ import annotations

import argparse
import csv
import json
import multiprocessing
import os
import signal
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from http.client import HTTPException
from itertools import pairwise
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from stand.common.results import new_run_id, stand_commit
from stand.video.analyze.metrics import ViewedFrame, freezes, measure
from stand.video.analyze.tags import read_jpeg
from stand.video.boards import only_run, prepared
from stand.video.camera import Camera
from stand.video.pattern.testcard import read_log
from stand.video.run import find_camera, resolve, wait_no_viewers
from stand.video.viewer.mjpeg import Recorder, StreamFrame, drop_stale

RUNS = Path("out/soak")
# As in make hil: its recordings with no impairment can be compared with this run.
SETTINGS = {"mode": {"width": 800, "height": 800, "fps": 50}, "quality": 40}
POLL_S = 10
WARM_UP_S = 300  # buffers are allocated and the chip gets warm: not a leak
# Free memory jumps by up to 80 KB between the answers. Over 55 minutes the trend is accurate to
# 7 KB per hour, over 40 minutes to about 12, on a shorter stretch it would say nothing.
MIN_TREND_S = 40 * 60
MAX_LOSS_KB = 20  # per hour
MEMORY = {"internal_free": "internal memory", "psram_free": "PSRAM"}
WORKERS = 2  # they read the tags during the recording and must not get in its way


def picked(status: dict[str, Any]) -> dict[str, Any]:
    """The part of the status to keep. The rest has the name of the Wi-Fi network and addresses."""
    stream, wifi, mem = status["stream"], status["net"]["wifi"], status["mem"]
    return {
        "uptime_s": status["uptime_s"],
        "reset": status["reset"],
        "chip_temp_c": status["chip_temp_c"],
        "capture_fps": stream["capture_fps"],
        "encode_ms": stream["encode_ms"],
        "errors": stream["errors"],
        "dropped": stream["dropped"],
        "clients": stream["clients"],
        "rssi": wifi["rssi"],
        "wifi_drops": wifi["drops"],
        **{name: mem[name] for name in ("internal_free", "internal_min_free")},
        **{name: mem[name] for name in ("psram_free", "psram_min_free")},
    }


class Poller:
    """Asks the camera for its status in the background."""

    def __init__(self, camera: Camera, path: Path) -> None:
        self.rows: list[dict[str, Any]] = []  # answers only
        self.unanswered = 0
        self._camera, self._path = camera, path
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="status", daemon=True)

    def _run(self) -> None:
        with self._path.open("w", newline="", encoding="utf-8") as f:
            out = None
            while not self._stop.is_set():
                now = time.time()
                try:
                    row = {"time": round(now, 1), **picked(self._camera.status())}
                except (OSError, HTTPException, ValueError):
                    self.unanswered += 1
                else:
                    self.rows.append(row)
                    if out is None:
                        out = csv.DictWriter(f, row)
                        out.writeheader()
                    out.writerow(row)
                    f.flush()
                self._stop.wait(max(0, now + POLL_S - time.time()))

    def __enter__(self) -> Poller:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join(2 * POLL_S)


def restarts(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The first answers after a restart: the uptime became smaller."""
    return [new for old, new in pairwise(rows) if new["uptime_s"] < old["uptime_s"]]


def drops(rows: Sequence[dict[str, Any]]) -> int:
    """How many times the Wi-Fi was lost during the run. A restart sets the counter to zero."""
    return sum(
        max(0, new["wifi_drops"] - old["wifi_drops"])
        if new["uptime_s"] >= old["uptime_s"]
        else new["wifi_drops"]
        for old, new in pairwise(rows)
    )


def per_hour(rows: Sequence[dict[str, Any]], name: str) -> float | None:
    """How fast a number grows or falls, a straight line through all the points.

    Only after the last restart, a restart frees the memory, and without the warm-up. None: what is
    left is shorter than ``MIN_TREND_S``.
    """
    start = max((r["time"] for r in restarts(rows)), default=rows[0]["time"]) + WARM_UP_S
    points = [(r["time"] / 3600, r[name]) for r in rows if r["time"] >= start]
    if not points or rows[-1]["time"] - start < MIN_TREND_S:
        return None
    hours, values = np.array(points).T
    return float(np.polyfit(hours - hours[0], values, 1)[0])


def longest_gap_ms(frames: Sequence[ViewedFrame], start_us: int, end_us: int) -> float:
    """The longest time without any frame, even with an old picture in it."""
    inside = [f.arrived_us for f in frames if start_us <= f.arrived_us < end_us]
    return max(b - a for a, b in pairwise([start_us, *inside, end_us])) / 1000


def summary(
    frames: Sequence[ViewedFrame], end_us: int, minutes: Sequence[dict], poller: Poller, breaks: int
) -> dict[str, Any]:
    start_us, rows = frames[0].arrived_us, poller.rows
    total = measure(frames, start_us, end_us)
    result = {
        "minutes": round(total.seconds / 60, 1),
        "frames": len(frames),
        "fps_mean": round(total.fps, 1),
        "fps_worst_minute": min(m["fps"] for m in minutes),
        "freezes": total.freezes,
        "freezes_per_min": round(total.freezes_per_min, 2),
        "frozen_pct": round(total.frozen_ms / 10 / total.seconds, 2),
        "longest_freeze_ms": round(total.longest_freeze_ms),
        "unread_tags_pct": round(100 * sum(f.reading is None for f in frames) / len(frames), 2),
        "stream_breaks": breaks,
        "status_unanswered": poller.unanswered,
    }
    if rows:
        result |= {
            "restarts": [{"time": r["time"], "reset": r["reset"]} for r in restarts(rows)],
            "wifi_drops": drops(rows),
            "clients_max": max(r["clients"] for r in rows),
            "chip_temp_max_c": max(r["chip_temp_c"] for r in rows),
            "rssi_worst": min(r["rssi"] for r in rows),
            "camera_errors": rows[-1]["errors"] - rows[0]["errors"],
        }
        for name in MEMORY:
            change = per_hour(rows, name)
            result[f"{name}_first"], result[f"{name}_last"] = rows[0][name], rows[-1][name]
            result[f"{name}_bytes_per_hour"] = None if change is None else round(change)
        for name in ("internal_min_free", "psram_min_free"):
            result[f"{name}_first"], result[f"{name}_last"] = rows[0][name], rows[-1][name]
    return result


def failures(result: dict[str, Any]) -> list[str]:
    """Why the firmware is not good enough. An empty list: nothing was found."""
    found = []
    if "restarts" not in result:
        found.append("the camera did not answer a single request for its status")
    elif result["restarts"]:
        reasons = ", ".join(r["reset"] for r in result["restarts"])
        found.append(f"the camera restarted, times: {len(result['restarts'])} ({reasons})")
    if result["stream_breaks"]:
        found.append(f"the video broke off, times: {result['stream_breaks']}")
    for name, title in MEMORY.items():
        change = result.get(f"{name}_bytes_per_hour")
        if change is not None and change < -MAX_LOSS_KB * 1024:
            lost = f"{-change / 1024:.0f} KB per hour, allowed {MAX_LOSS_KB}"
            found.append(f"{title} is running out: {lost}")
    return found


def _start_worker() -> None:
    os.nice(10)
    cv2.setNumThreads(1)
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the main process handles Ctrl+C


def _taken(recorder: Recorder) -> list[StreamFrame]:
    """Takes the frames away from the recorder: an hour of pictures does not fit in memory."""
    frames, recorder.frames = recorder.frames, []
    time.sleep(0.1)  # the recorder may be adding a frame to the old list at this moment
    return frames


def record(camera: str, testcard: str, minutes: int, out: Path) -> dict[str, Any]:
    """Watches the camera for ``minutes`` minutes. After Ctrl+C the full minutes are counted."""
    session = read_log(testcard, limit=1).session
    frames: list[ViewedFrame] = []
    table: list[dict[str, Any]] = []
    # Not fork: if OpenCV has already worked in this process, forked workers hang.
    spawn = multiprocessing.get_context("spawn")
    with (
        ProcessPoolExecutor(WORKERS, mp_context=spawn, initializer=_start_worker) as pool,
        (out / "minutes.csv").open("w", newline="", encoding="utf-8") as f,
        Poller(Camera(camera), out / "status.csv") as poller,
        Recorder(camera) as recorder,
    ):
        writer = None
        start_us = end_us = recorder.opened_us
        try:
            for minute in range(1, minutes + 1):
                end_us = start_us + 60_000_000
                time.sleep(max(0, end_us / 1e6 + 0.5 - time.time()))
                new = drop_stale(_taken(recorder))
                readings = pool.map(read_jpeg, [frame.jpeg for frame in new], chunksize=16)
                frames += [
                    ViewedFrame(frame.camera_us, frame.arrived_us, reading)
                    for frame, reading in zip(new, readings, strict=True)
                ]
                stats = measure(frames, start_us, end_us)
                row = {
                    "minute": minute,
                    "clock": datetime.fromtimestamp(end_us / 1e6).strftime("%H:%M:%S"),
                    "fps": round(stats.fps, 1),
                    "freezes": stats.freezes,
                    "longest_freeze_ms": round(stats.longest_freeze_ms),
                    "longest_gap_ms": round(longest_gap_ms(frames, start_us, end_us)),
                    "breaks": recorder.breaks,
                    "unread": sum(f.reading is None for f in frames[-len(new) :]) if new else 0,
                    "unanswered": poller.unanswered,
                    "restarts": len(restarts(poller.rows)),
                    **({} if not poller.rows else poller.rows[-1]),
                }
                try:
                    now = read_log(testcard, limit=1).session
                    row["testcard"] = "ok" if now == session else "restarted"
                    session = now
                except (OSError, HTTPException, ValueError, RuntimeError) as e:
                    row["testcard"] = type(e).__name__
                table.append(row)
                if writer is None and poller.rows:
                    writer = csv.DictWriter(f, row, restval="", extrasaction="ignore")
                    writer.writeheader()
                if writer:
                    writer.writerow(row)
                    f.flush()
                print(
                    f"{row['clock']}  {minute:>3} min  {row['fps']:>5} fps  "
                    f"freezes {row['freezes']:>2}, longest {row['longest_freeze_ms']:>5} ms  "
                    f"breaks {row['breaks']}  restarts {row['restarts']}  "
                    f"Wi-Fi drops {row.get('wifi_drops', '?')}  "
                    f"free {row.get('internal_free', 0) // 1024} / "
                    f"{row.get('psram_free', 0) // 1024} KB  "
                    f"{row.get('chip_temp_c', '?')} °C  TestCard {row['testcard']}",
                    flush=True,
                )
                start_us = end_us
        except KeyboardInterrupt:
            print("\nstopped earlier, the full minutes are counted", file=sys.stderr)
            end_us = start_us
    if not table or not frames:
        raise RuntimeError(f"nothing was recorded: {recorder.error or 'no full minute'}")

    with (out / "pauses.csv").open("w", newline="", encoding="utf-8") as f:
        pauses = csv.writer(f)
        pauses.writerow(["begin", "ms"])
        for begin, end in freezes(frames, frames[0].arrived_us, end_us):
            pauses.writerow(
                [datetime.fromtimestamp(begin / 1e6).isoformat(), (end - begin) // 1000]
            )
    return summary(frames, end_us, table, poller, recorder.breaks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stand.video.soak")
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    parser.add_argument("--minutes", type=int, default=60, help="how long to watch")
    parser.add_argument("--out", type=Path, default=RUNS, help="where to write")
    args = parser.parse_args(argv)
    if args.minutes < 1:
        parser.error("--minutes: at least 1")
    # The camera settings must be put back even if the process is stopped.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: sys.exit(1))
    try:
        camera, testcard = find_camera(args.camera), resolve(args.testcard)[1]
        with only_run(camera):
            status = wait_no_viewers(camera)
            if status["record"]["recording"]:
                raise RuntimeError("the camera is recording to the card: stop it first")
            run_id = new_run_id()
            out = args.out / run_id.replace(":", "-")
            out.mkdir(parents=True)
            version = f"p4-camera-{status['fw']['version']}"
            print(f"{version}, {args.minutes} min, results: {out}", flush=True)
            with prepared(camera, testcard, SETTINGS):
                result = record(camera, testcard, args.minutes, out)
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    found = failures(result)
    result = {"version": version, "commit": stand_commit(), "run_id": run_id, **result}
    result["failures"] = found
    text = json.dumps(result, indent=2, ensure_ascii=False)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    if any(result.get(f"{name}_bytes_per_hour") is None for name in MEMORY):
        print(f"memory was not checked: it needs {MIN_TREND_S // 60} minutes after the warm-up")
    print("\n".join(f"FAIL: {reason}" for reason in found) or "PASS")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
