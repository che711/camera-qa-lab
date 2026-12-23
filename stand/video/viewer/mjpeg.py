"""Приём MJPEG с камеры (``GET /stream``): кадры с номером, временем камеры и временем прихода."""

from __future__ import annotations

import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import BinaryIO

TIMEOUT_S = 10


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


def record(camera_url: str, seconds: float) -> list[StreamFrame]:
    """Пишет поток в память. Разбирать кадры лучше после: иначе время прихода поплывёт."""
    frames = []
    deadline = time.monotonic() + seconds
    with urllib.request.urlopen(f"{camera_url}/stream", timeout=TIMEOUT_S) as response:
        for frame in parse_mjpeg(response):
            frames.append(frame)
            if time.monotonic() >= deadline:
                break
    return frames
