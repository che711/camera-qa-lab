"""Экран Measure на TestCard: открыть и прочитать лог, какой кадр когда показан."""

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
    frame: int  # номер кадра с начала сессии
    tag: int  # номер метки: frame % 587
    shown_us: int  # время показа по часам TestCard, Unix
    synced: bool  # часы были сверены по NTP


@dataclass(frozen=True)
class ShownLog:
    session: str  # меняется при каждом входе на экран Measure
    next: int  # номер кадра, который будет показан следующим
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
    raise AssertionError("недостижимо")


def open_measure(testcard_url: str) -> None:
    """Открывает экран Measure и ждёт первого кадра в логе."""
    url = f"{testcard_url}/api/screen?name=measure"
    with urllib.request.urlopen(url, b"", timeout=TIMEOUT_S):
        pass
    deadline = time.monotonic() + OPEN_S
    while not _get(testcard_url, 0, 1)["running"]:
        if time.monotonic() > deadline:
            raise RuntimeError("на TestCard не открылся экран Measure")
        time.sleep(0.2)


def read_log(testcard_url: str, start: int = 0, limit: int | None = None) -> ShownLog:
    """Кадры от ``start`` до последнего на момент запроса, но не больше ``limit``."""
    page = _get(testcard_url, start, min(limit or PAGE, PAGE))
    if not page["running"]:
        raise RuntimeError("на TestCard не открыт экран Measure")
    session, end = page["session"], page["next"]
    if limit is not None:
        end = min(end, start + limit)
    rows = page["frames"]
    while rows and rows[-1][0] + 1 < end:
        page = _get(testcard_url, rows[-1][0] + 1, min(end - rows[-1][0] - 1, PAGE))
        if page["session"] != session or not page["frames"]:
            raise RuntimeError("экран Measure на TestCard перезапустили, пока читался лог")
        rows += page["frames"]
    return ShownLog(
        session=session,
        next=page["next"],
        period_ms=page["period_ms"],
        frames=[ShownFrame(row[0], row[1], row[2], bool(row[4])) for row in rows],
    )
