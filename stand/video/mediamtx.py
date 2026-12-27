"""Видеосервер MediaMTX: принимает поток камеры и отдаёт его браузеру по WebRTC.

Сама программа в git не лежит: ``make mediamtx`` скачивает нужную версию и сверяет контрольную
сумму. Настройки — в ``mediamtx.yml`` рядом.
"""

from __future__ import annotations

import socket
import time
from pathlib import Path
from types import TracebackType

import yaml

from stand.common.process import Background

CONFIG = Path(__file__).with_name("mediamtx.yml")
START_S = 10

_settings = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
_RTSP, _HTTP = _settings["rtspAddress"], _settings["webrtcAddress"]
_STREAM = next(iter(_settings["paths"]))

PUBLISH_URL = f"rtsp://{_RTSP}/{_STREAM}"  # сюда шлёт видео камера
PLAYER_URL = f"http://{_HTTP}/{_STREAM}"  # эту страницу открывает зритель


def _answers(address: str) -> bool:
    host, port = address.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=1).close()
    except OSError:
        return False
    return True


class MediaMTX:
    """Работает, пока открыт ``with``; внутрь попадаем, когда сервер уже отвечает."""

    def __init__(self, program: Path) -> None:
        self._program = program
        self._server = Background([str(program), str(CONFIG)])

    @property
    def log(self) -> str:
        """Вывод сервера, появляется после остановки."""
        return self._server.log

    def check(self) -> None:
        """RuntimeError с выводом сервера, если он завершился."""
        self._server.check()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + START_S
        while not _answers(_HTTP):
            self.check()
            if time.monotonic() > deadline:
                raise RuntimeError(f"MediaMTX не отвечает на {_HTTP} уже {START_S} с")
            time.sleep(0.05)

    def __enter__(self) -> MediaMTX:
        if not self._program.is_file():
            raise RuntimeError(f"нет {self._program}, скачайте MediaMTX: make mediamtx")
        for address in (_RTSP, _HTTP):  # иначе за наш сервер сошёл бы чужой
            if _answers(address):
                raise RuntimeError(f"адрес {address} занят: уже работает другой видеосервер?")
        self._server.__enter__()
        try:
            self._wait_ready()
        except BaseException as e:
            self._server.__exit__(type(e), e, e.__traceback__)
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._server.__exit__(exc_type, exc, tb)
