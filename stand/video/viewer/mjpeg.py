"""Receiving MJPEG from the camera (``GET /stream``): frame number, camera time, arrival time."""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from itertools import pairwise
from types import TracebackType
from typing import BinaryIO
from urllib.parse import urlsplit

from stand.common import login

TIMEOUT_S = 10  # the viewer puts up with this much silence, then connects again
RETRY_S = 1
STALE_US_PER_FRAME = 500_000  # the camera takes at least 30 fps, that is 33 ms per frame


@dataclass(frozen=True)
class StreamFrame:
    seq: int  # frame number at the camera: a jump means skipped frames
    camera_us: int  # when the frame came from the sensor, by the camera clock (since power-on)
    arrived_us: int  # when the whole frame was received, by the computer clock, Unix
    jpeg: bytes


def _now_us() -> int:
    return time.time_ns() // 1000


def parse_mjpeg(stream: BinaryIO, now_us: Callable[[], int] = _now_us) -> Iterator[StreamFrame]:
    """Parses ``multipart/x-mixed-replace``. An unfinished last frame is dropped."""
    headers: dict[str, str] = {}
    while line := stream.readline():
        name, colon, value = line.decode("latin-1").partition(":")
        if colon:
            headers[name.strip().lower()] = value.strip()
            continue
        if line.strip() or "content-length" not in headers:
            continue  # the boundary or the empty line before it
        size = int(headers["content-length"])
        jpeg = stream.read(size)
        if len(jpeg) < size:
            return
        yield StreamFrame(
            seq=int(headers["x-seq"]),
            camera_us=int(headers["x-timestamp-us"]),
            arrived_us=now_us(),
            jpeg=jpeg,
        )
        headers = {}


def drop_stale(frames: list[StreamFrame]) -> list[StreamFrame]:
    """Removes the old frames that the camera sends when the stream is opened.

    Without viewers the camera does not encode, and the first frame to arrive is the last one of the
    previous viewing. After it the camera time jumps, while the frame number hardly changes. On a
    slow network both grow: the camera keeps shooting, some of the frames just do not get through.
    """
    stale = {
        i
        for i, (frame, after) in enumerate(pairwise(frames))
        if after.camera_us - frame.camera_us > STALE_US_PER_FRAME * max(after.seq - frame.seq, 1)
    }
    return [frame for i, frame in enumerate(frames) if i not in stale]


class Recorder:
    """Records the stream into memory in the background and, like a viewer, reconnects if it breaks.

    Decode the frames after the recording, otherwise the arrival times will drift::

        with Recorder("http://p4cam.local") as recorder:
            time.sleep(10)
        recorder.frames
    """

    def __init__(self, camera_url: str) -> None:
        self.frames: list[StreamFrame] = []
        self.breaks = 0  # how many times the stream broke off or did not open
        self.error: Exception | None = None  # the reason for the last break
        self.opened_us = 0
        self.closed_us = 0
        self._url, url = camera_url, urlsplit(camera_url)
        self._address = (url.hostname or camera_url, url.port or 80)
        self._socket: socket.socket | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="mjpeg", daemon=True)

    def _view(self) -> None:
        connection = HTTPConnection(*self._address, timeout=TIMEOUT_S)
        try:
            connection.connect()
            self._socket = connection.sock
            connection.request("GET", "/stream", headers=login.headers(self._url))
            with connection.getresponse() as response:
                if response.status != 200:
                    raise HTTPException(f"the camera answered {response.status} to /stream")
                for frame in parse_mjpeg(response):
                    self.frames.append(frame)
                    if self._stop.is_set():
                        return
            raise HTTPException("the camera closed the stream")
        finally:
            connection.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._view()
            except (OSError, HTTPException, ValueError) as e:
                if self._stop.is_set():
                    return  # we closed the connection ourselves
                self.error = e
                self.breaks += 1
                self._stop.wait(RETRY_S)

    def __enter__(self) -> Recorder:
        self.opened_us = _now_us()
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.closed_us = _now_us()
        self._stop.set()
        if self._socket is not None:
            with contextlib.suppress(OSError):
                self._socket.shutdown(socket.SHUT_RDWR)  # wakes up the read if there are no frames
        self._thread.join(TIMEOUT_S + RETRY_S)
        self.frames = drop_stale(self.frames)


def record(camera_url: str, seconds: float) -> list[StreamFrame]:
    """Records the stream for ``seconds`` seconds. RuntimeError with the reason if no frame came."""
    with Recorder(camera_url) as recorder:
        time.sleep(seconds)
    if not recorder.frames:
        raise RuntimeError(f"the camera sent no frames: {recorder.error or 'the stream is silent'}")
    return recorder.frames
