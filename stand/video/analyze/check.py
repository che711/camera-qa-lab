"""Checking the tags that were read against the TestCard log.

The clocks of the camera and the TestCard are not synchronized with each other, but they run at the
same rate. So the difference "frame time at the camera minus the time the tag was shown" must be
almost constant: a tag stays on the screen for one period, and the spread fits in it. A number that
was read wrong stands out by a period or more.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

from stand.video.analyze.tags import TagReading
from stand.video.pattern.testcard import ShownFrame


@dataclass(frozen=True)
class LogCheck:
    matched: int  # the number matched the log
    wrong: int  # the tag was read, but it could not have been on the screen at that time
    spread_ms: tuple[float, float]  # deviations of the matched ones from the median: from and to
    shown: int  # how many frames the TestCard showed during the recording
    seen: int  # how many of them got into at least one camera frame


def check_against_log(
    readings: Sequence[tuple[int, TagReading]],
    log: Sequence[ShownFrame],
    first: int,
    period_ms: int,
) -> LogCheck:
    """``readings`` are pairs "frame time at the camera, tag"; ``first`` is the number of the
    TestCard frame that was on the screen at about the start of the recording.
    """
    by_tag: dict[int, list[ShownFrame]] = {}
    for shown in log:
        by_tag.setdefault(shown.tag, []).append(shown)
    start = next((s for s in log if s.frame >= first), None)
    if not readings or start is None:
        return LogCheck(0, len(readings), (0.0, 0.0), 0, 0)

    # Tag numbers repeat about every half a minute: of the equal ones, take the closest in time.
    guess = readings[0][0] - start.shown_us
    found = []
    for camera_us, reading in readings:
        same = by_tag.get(reading.tag)
        if same:
            shown = min(same, key=lambda s: abs(camera_us - s.shown_us - guess))
            found.append((camera_us - shown.shown_us, shown.frame, reading))
    if not found:
        return LogCheck(0, len(readings), (0.0, 0.0), 0, 0)
    middle = median(delta for delta, _, _ in found)
    good = [
        ((delta - middle) / 1000, frame, reading)
        for delta, frame, reading in found
        if abs(delta - middle) <= period_ms * 1000
    ]

    seen = set()
    for _, frame, reading in good:
        seen.add(frame)
        if reading.mixed:  # the second tag is visible too: the next or the previous one
            seen.add(frame + 1 if reading.share < 0.5 else frame - 1)
    deltas = [delta for delta, _, _ in good]
    return LogCheck(
        matched=len(good),
        wrong=len(readings) - len(good),
        spread_ms=(min(deltas), max(deltas)),
        shown=max(seen) - min(seen) + 1,
        seen=len(seen),
    )
