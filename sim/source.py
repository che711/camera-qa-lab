"""Замена камеры, которая снимает TestCard: рисует экран и отправляет его потоком H.264.

Кодирует и отправляет ``ffmpeg``: он работает отдельным процессом, кадры получает через stdin и
отдаёт видео на сервер по RTSP.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
import time
from types import TracebackType

from sim.testcard import HEIGHT, PERIOD_MS, WIDTH, draw
from stand.common.process import Background

FPS = 30  # как у камеры на P4: чаще, чем меняется метка, чтобы каждый номер попал в кадр


def shown_frame(camera_frame: int) -> int:
    """Какой кадр TestCard на экране, когда камера снимает свой кадр ``camera_frame``."""
    return camera_frame * 1000 // (FPS * PERIOD_MS)


def _ffmpeg(url: str) -> list[str]:
    raw = f"-f rawvideo -pixel_format gray -video_size {WIDTH}x{HEIGHT} -framerate {FPS} -i pipe:0"
    # zerolatency и baseline — без B-кадров: WebRTC их не умеет. Ключевой кадр раз в секунду:
    # зритель начинает показ только с него.
    h264 = f"-c:v libx264 -preset veryfast -tune zerolatency -profile:v baseline -g {FPS}"
    out = "-pix_fmt yuv420p -f rtsp -rtsp_transport tcp"
    return ["ffmpeg", "-hide_banner", "-loglevel", "warning", *f"{raw} {h264} {out}".split(), url]


class Source:
    """Шлёт видео на ``url``, пока не закроют::

    with Source("rtsp://127.0.0.1:8554/camera"):
        ...
    """

    def __init__(self, url: str) -> None:
        # На сколько секунд каждый кадр отстал от графика. Растёт — компьютер не успевает.
        self.late_s: list[float] = []
        self._ffmpeg = Background(_ffmpeg(url), stdin=subprocess.PIPE)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="source", daemon=True)

    def _run(self) -> None:
        start = time.monotonic()
        frame = 0
        # Время каждого кадра считается от старта: задержка одного не сдвигает остальные.
        while not self._stop.wait(max(0.0, start + frame / FPS - time.monotonic())):
            try:
                self._ffmpeg.stdin.write(draw(shown_frame(frame)).tobytes())
            except OSError:
                return  # ffmpeg завершился, причину покажет check()
            self.late_s.append(time.monotonic() - start - frame / FPS)
            frame += 1

    @property
    def log(self) -> str:
        """Вывод ffmpeg, появляется после остановки."""
        return self._ffmpeg.log

    def check(self) -> None:
        """RuntimeError с выводом ffmpeg, если он завершился."""
        self._ffmpeg.check()

    def __enter__(self) -> Source:
        self._ffmpeg.__enter__()
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join(1)
        if not self._thread.is_alive():
            # Пока вход открыт, ffmpeg ждёт следующий кадр и на просьбу завершиться не отвечает.
            with contextlib.suppress(OSError):
                self._ffmpeg.stdin.close()
        self._ffmpeg.__exit__(exc_type, exc, tb)
        self._thread.join()
