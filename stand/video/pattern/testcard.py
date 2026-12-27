"""The Measure screen on the TestCard: open it and read the log of which frame was shown when."""

from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass
from typing import Any

TIMEOUT_S = 6
ATTEMPTS = 3
PAGE = 1000
OPEN_S = 5


@dataclass(frozen=True)
class ShownFrame:
    frame: int  # frame number since the start of the session
    tag: int  # tag number: frame % 587
    shown_us: int  # time it was shown by the TestCard clock, Unix
    synced: bool  # the clock had been set over NTP


@dataclass(frozen=True)
class ShownLog:
    session: str  # changes every time the Measure screen is opened
    next: int  # number of the frame that will be shown next
    period_ms: int
    frames: list[ShownFrame]


def _get(testcard_url: str, start: int, limit: int) -> dict[str, Any]:
    url = f"{testcard_url}/api/frames?from={start}&limit={limit}"
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:
                return json.load(response)
        except OSError:
            if attempt == ATTEMPTS:
                raise
            time.sleep(0.5)
    raise AssertionError("unreachable")


def open_measure(testcard_url: str) -> None:
    """Opens the Measure screen and waits for the first frame in the log."""
    url = f"{testcard_url}/api/screen?name=measure"
    with urllib.request.urlopen(url, b"", timeout=TIMEOUT_S):
        pass
    deadline = time.monotonic() + OPEN_S
    while not _get(testcard_url, 0, 1)["running"]:
        if time.monotonic() > deadline:
            raise RuntimeError("the Measure screen did not open on the TestCard")
        time.sleep(0.2)


def read_log(testcard_url: str, start: int = 0, limit: int | None = None) -> ShownLog:
    """Frames from ``start`` to the last one at the time of the request, at most ``limit``."""
    page = _get(testcard_url, start, min(limit or PAGE, PAGE))
    if not page["running"]:
        raise RuntimeError("the Measure screen is not open on the TestCard")
    session, end = page["session"], page["next"]
    if limit is not None:
        end = min(end, start + limit)
    rows = page["frames"]
    while rows and rows[-1][0] + 1 < end:
        page = _get(testcard_url, rows[-1][0] + 1, min(end - rows[-1][0] - 1, PAGE))
        if page["session"] != session or not page["frames"]:
            raise RuntimeError("the Measure screen was restarted while its log was being read")
        rows += page["frames"]
    return ShownLog(
        session=session,
        next=page["next"],
        period_ms=page["period_ms"],
        frames=[ShownFrame(row[0], row[1], row[2], bool(row[4])) for row in rows],
    )
