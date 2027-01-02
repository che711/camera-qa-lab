"""Receiving events from the camera: ``GET /api/detect/events``.

The receiver behaves like a real one: it waits on one connection, and if this breaks off or falls
silent, it connects again and asks for everything after the last event it has.
"""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import threading
import time
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

from stand.common import login
from stand.detection import coco

log = logging.getLogger(__name__)

SEARCH = "/api/detect"
JOURNAL = f"{SEARCH}/events"
# With no events the camera sends a line every 5 s. Two of them are missing: the connection is dead.
SILENCE_S = 12
RETRY_S = 1
CLOCK_SAMPLES = 20
NO_EVENTS = 9_999_999  # after this number there are none: only the line about the journal comes


def now_us() -> int:
    return time.time_ns() // 1000


@dataclass(frozen=True)
class Event:
    """One line of the journal. The times are of the camera clock, since its start."""

    n: int
    appeared: bool  # False: gone
    score: float
    frame_us: int  # when the frame that decided came from the sensor
    event_us: int  # when the event was written down

    @classmethod
    def of(cls, line: dict[str, Any]) -> Event:
        appeared = line["event"] == "appeared"
        return cls(line["n"], appeared, line["score"], line["frame_us"], line["event_us"])


class Receiver:
    """Receives events in the background, until the end of ``with``::

    with Receiver("http://p4cam.local", after=7) as receiver:
        ...
    receiver.arrived   # number of the event → when it came, by the computer clock, Unix
    """

    def __init__(self, camera: str, after: int) -> None:
        self.arrived: dict[int, int] = {}
        self.latest: dict[str, Any] = {}  # the last event
        self.breaks = 0  # how many times the connection broke off or did not open
        self.error: Exception | None = None  # the reason for the last break
        self.session: int | None = None  # changes when the camera restarts
        self.last = after
        self._url, url = camera, urlsplit(camera)
        self._address = (url.hostname or camera, url.port or 80)
        self._socket: socket.socket | None = None
        self._stop, self._ready = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, name="events", daemon=True)

    def _take(self, line: dict[str, Any], arrived_us: int) -> None:
        if "n" in line:
            self.arrived[line["n"]] = arrived_us
            self.latest, self.last = line, line["n"]
            return
        if self.session not in (None, line["session"]):
            raise HTTPException("the camera has restarted, its journal is new")
        self.session = line["session"]
        self._ready.set()

    def _listen(self) -> None:
        connection = HTTPConnection(*self._address, timeout=SILENCE_S)
        try:
            connection.connect()
            self._socket = connection.sock
            path, headers = f"{JOURNAL}?after={self.last}", login.headers(self._url)
            connection.request("GET", path, headers=headers)
            with connection.getresponse() as response:
                if response.status != 200:
                    raise HTTPException(f"the camera answered {response.status} to {JOURNAL}")
                for text in response:
                    self._take(json.loads(text), now_us())
                    if self._stop.is_set():
                        return
            raise HTTPException("the camera ended the answer")
        finally:
            connection.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._listen()
            except (OSError, HTTPException, ValueError) as e:
                if self._stop.is_set():
                    return  # we closed the connection ourselves
                self.error = e
                self.breaks += 1
                log.info("events: %r, connecting again after event %d", e, self.last)
                self._stop.wait(RETRY_S)

    def __enter__(self) -> Receiver:
        self._thread.start()
        if not self._ready.wait(SILENCE_S):
            self._close()
            raise RuntimeError(f"the camera does not send events: {self.error or 'silence'}")
        return self

    def _close(self) -> None:
        self._stop.set()
        if self._socket is not None:
            with contextlib.suppress(OSError):
                self._socket.shutdown(socket.SHUT_RDWR)  # wakes up the read
        self._thread.join(SILENCE_S + RETRY_S)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._close()


def journal(camera: str, after: int) -> tuple[dict[str, Any], list[Event]]:
    """What the camera has written down after this number: the facts about the journal, the events.

    Asked over a good network, it tells what the camera has seen, whether that arrived or not.
    """
    lines = coco.request(f"{camera}{JOURNAL}?after={after}&wait=0").splitlines()
    first, *events = map(json.loads, lines)
    return first, [Event.of(line) for line in events]


@dataclass(frozen=True)
class Moment:
    """The camera clock against the computer clock at one moment."""

    camera_us: int
    ahead_us: float  # the computer clock minus the camera clock
    error_us: float  # the true value is no further than this


def moment(camera: str) -> Moment:
    """The answer was written between the question and its arrival. The narrowest of many counts."""
    low, high, camera_us = -float("inf"), float("inf"), 0
    for _ in range(CLOCK_SAMPLES):
        asked = now_us()
        camera_us = journal(camera, NO_EVENTS)[0]["camera_us"]
        low, high = max(low, asked - camera_us), min(high, now_us() - camera_us)
    if low > high:
        raise RuntimeError("the clock of this computer was changed during the measurement")
    return Moment(camera_us, (low + high) / 2, (high - low) / 2)


@dataclass(frozen=True)
class Clock:
    """The camera clock → the computer clock. Two moments, because quartz clocks drift apart."""

    start: Moment
    end: Moment

    def to_computer(self, camera_us: int) -> float:
        span = self.end.camera_us - self.start.camera_us
        share = (camera_us - self.start.camera_us) / span if span else 0.0
        return camera_us + self.start.ahead_us + share * (self.end.ahead_us - self.start.ahead_us)

    @property
    def error_ms(self) -> float:
        return max(self.start.error_us, self.end.error_us) / 1000
