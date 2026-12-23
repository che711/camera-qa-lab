"""Приём MJPEG с камеры (``GET /stream``): кадры с номером, временем камеры и временем прихода."""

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

TIMEOUT_S = 10  # столько тишины зритель терпит, потом подключается заново
RETRY_S = 1
STALE_US_PER_FRAME = 500_000  # камера снимает не реже 30 к/с, то есть 33 мс на кадр


@dataclass(frozen=True)
class StreamFrame:
    seq: int  # номер кадра у камеры: скачок — кадры пропущены
    camera_us: int  # когда кадр пришёл с сенсора, по часам камеры (от её включения)
    arrived_us: int  # когда кадр принят целиком, по часам компьютера, Unix
    jpeg: bytes


def _now_us() -> int:
    return time.time_ns() // 1000


def parse_mjpeg(stream: BinaryIO, now_us: Callable[[], int] = _now_us) -> Iterator[StreamFrame]:
    """Разбирает ``multipart/x-mixed-replace``. Недокачанный последний кадр отбрасывается."""
    headers: dict[str, str] = {}
    while line := stream.readline():
        name, colon, value = line.decode("latin-1").partition(":")
        if colon:
            headers[name.strip().lower()] = value.strip()
            continue
        if line.strip() or "content-length" not in headers:
            continue  # граница или пустая строка перед ней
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
    """Убирает старые кадры, которые камера отдаёт при открытии потока.

    Без зрителей камера не кодирует, и первым приходит последний кадр прошлого просмотра. После
    него время камеры прыгает, а номер кадра почти нет. На медленной сети растут оба: камера
    продолжает снимать, просто часть кадров не доходит.
    """
    stale = {
        i
        for i, (frame, after) in enumerate(pairwise(frames))
        if after.camera_us - frame.camera_us > STALE_US_PER_FRAME * max(after.seq - frame.seq, 1)
    }
    return [frame for i, frame in enumerate(frames) if i not in stale]


class Recorder:
    """Пишет поток в память в фоне и, как зритель, после обрыва подключается снова.

    Разбирать кадры лучше после записи: иначе время прихода поплывёт::

        with Recorder("http://p4cam.local") as recorder:
            time.sleep(10)
        recorder.frames
    """

    def __init__(self, camera_url: str) -> None:
        self.frames: list[StreamFrame] = []
        self.breaks = 0  # сколько раз поток обрывался или не открывался
        self.error: Exception | None = None  # причина последнего обрыва
        self.opened_us = 0
        self.closed_us = 0
        url = urlsplit(camera_url)
        self._address = (url.hostname or camera_url, url.port or 80)
        self._socket: socket.socket | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="mjpeg", daemon=True)

    def _view(self) -> None:
        connection = HTTPConnection(*self._address, timeout=TIMEOUT_S)
        try:
            connection.connect()
            self._socket = connection.sock
            connection.request("GET", "/stream")
            with connection.getresponse() as response:
                if response.status != 200:
                    raise HTTPException(f"камера ответила {response.status} на /stream")
                for frame in parse_mjpeg(response):
                    self.frames.append(frame)
                    if self._stop.is_set():
                        return
            raise HTTPException("камера закрыла поток")
        finally:
            connection.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._view()
            except (OSError, HTTPException, ValueError) as e:
                if self._stop.is_set():
                    return  # это мы сами закрыли соединение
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
                self._socket.shutdown(socket.SHUT_RDWR)  # будит чтение, если кадров нет
        self._thread.join(TIMEOUT_S + RETRY_S)
        self.frames = drop_stale(self.frames)


def record(camera_url: str, seconds: float) -> list[StreamFrame]:
    """Записывает поток ``seconds`` секунд. Не пришло ни кадра — RuntimeError с причиной."""
    with Recorder(camera_url) as recorder:
        time.sleep(seconds)
    if not recorder.frames:
        raise RuntimeError(f"камера не прислала кадров: {recorder.error or 'поток молчит'}")
    return recorder.frames
