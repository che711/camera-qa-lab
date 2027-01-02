"""Checks that the camera reads the tags: ``python -m stand.video.analyze --seconds 10``.

Needs both boards, with the Measure screen open on the TestCard. Exit code 1 means that no tags are
visible or the numbers did not match the TestCard log.
"""

from __future__ import annotations

import argparse
import sys
from http.client import HTTPException

from stand.video.analyze.check import check_against_log
from stand.video.analyze.tags import read_jpeg
from stand.video.pattern.testcard import read_log
from stand.video.run import find_camera
from stand.video.viewer.mjpeg import record


def run(camera: str, testcard: str, seconds: float) -> int:
    before = read_log(testcard, limit=1)
    frames = record(camera, seconds)
    # 2 s to spare: the stream takes time to open, and the time of the first frame is approximate.
    log = read_log(testcard, start=max(0, before.next - 2000 // before.period_ms))
    if log.session != before.session:
        raise RuntimeError("the Measure screen on the TestCard was restarted during the recording")
    if len(frames) < 2:
        raise RuntimeError("the camera sent only one frame")

    readings = [(f.camera_us, read_jpeg(f.jpeg)) for f in frames]
    good = [(at, reading) for at, reading in readings if reading is not None]
    span = (frames[-1].arrived_us - frames[0].arrived_us) / 1e6
    lost = frames[-1].seq - frames[0].seq + 1 - len(frames)
    unread = len(frames) - len(good)
    mixed = sum(reading.mixed for _, reading in good)
    print(f"frames: {len(frames)} in {span:.1f} s, {(len(frames) - 1) / span:.1f} fps")
    print(f"missing by the camera's frame numbers: {lost}")
    print(f"tag not read: {unread} ({100 * unread / len(frames):.1f} %)")
    print(f"frames with two tags: {mixed}")
    if not good:
        print("not a single tag: check that it is in the frame with all of its white margin")
        return 1

    check = check_against_log(good, log.frames, before.next, log.period_ms)
    low, high = check.spread_ms
    print(f"matched the TestCard log: {check.matched} of {len(good)}", end="")
    print(f", spread {low:+.0f}…{high:+.0f} ms")
    print(f"tags shown: {check.shown}, caught by the camera: {check.seen}")
    return 1 if check.wrong else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stand.video.analyze")
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    parser.add_argument("--seconds", type=float, default=10, help="how long to record")
    args = parser.parse_args(argv)
    try:
        return run(find_camera(args.camera), args.testcard.rstrip("/"), args.seconds)
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
