"""What the viewer saw: frames per second, freezes and how far the picture lagged behind."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from stand.video.analyze.tags import TagReading

FREEZE_MS = 200  # the number in the tag does not change for longer than this: a freeze


@dataclass(frozen=True)
class ViewedFrame:
    camera_us: int  # when the frame came from the sensor, camera clock
    arrived_us: int  # when it reached the viewer, computer clock
    reading: TagReading | None


@dataclass(frozen=True)
class ViewStats:
    seconds: float
    fps: float
    freezes: int
    frozen_ms: float  # how long the picture stood still in total
    longest_freeze_ms: float
    # Arrival time minus the frame time at the camera. The clocks differ, so the number itself means
    # nothing, only the difference from a run over a clean network does. None: there were no frames.
    lag_p50_ms: float | None
    lag_p95_ms: float | None

    @property
    def freezes_per_min(self) -> float:
        return self.freezes * 60 / self.seconds

    @property
    def frozen_ms_per_min(self) -> float:
        return self.frozen_ms * 60 / self.seconds


def changes(frames: Sequence[ViewedFrame]) -> list[int]:
    """When the viewer saw a new number. A frame that was not read does not count as new."""
    moments, last = [], None
    for frame in frames:
        if frame.reading is not None and frame.reading.tag != last:
            last = frame.reading.tag
            moments.append(frame.arrived_us)
    return moments


def freezes(frames: Sequence[ViewedFrame], start_us: int, end_us: int) -> list[tuple[int, int]]:
    """Begin and end of every freeze in a stretch. What is outside the stretch is cut off."""
    moments = changes(frames)
    # If nothing arrived before the end of the stretch, the picture stood still until the very end.
    edges = [min([start_us, *moments]), *moments, max([end_us, *moments])]
    found = []
    for begin, end in pairwise(edges):
        inside = max(begin, start_us), min(end, end_us)
        if end - begin > FREEZE_MS * 1000 and inside[0] < inside[1]:
            found.append(inside)
    return found


def measure(frames: Sequence[ViewedFrame], start_us: int, end_us: int) -> ViewStats:
    """Statistics for a stretch. ``frames`` is the whole recording: a freeze may start before it."""
    frozen = [(end - begin) / 1000 for begin, end in freezes(frames, start_us, end_us)]
    inside = [f for f in frames if start_us <= f.arrived_us < end_us]
    lags = [(f.arrived_us - f.camera_us) / 1000 for f in inside]
    seconds = (end_us - start_us) / 1e6
    return ViewStats(
        seconds=seconds,
        fps=len(inside) / seconds,
        freezes=len(frozen),
        frozen_ms=sum(frozen),
        longest_freeze_ms=max(frozen, default=0.0),
        lag_p50_ms=float(np.percentile(lags, 50)) if lags else None,
        lag_p95_ms=float(np.percentile(lags, 95)) if lags else None,
    )


def recovery_ms(frames: Sequence[ViewedFrame], outage_end_us: int) -> float | None:
    """From the end of the outage to the first new number. None: the video never came back."""
    after = [moment for moment in changes(frames) if moment >= outage_end_us]
    return (after[0] - outage_end_us) / 1000 if after else None
