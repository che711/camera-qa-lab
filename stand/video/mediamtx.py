"""The MediaMTX video server: takes the camera stream and gives it to the browser over WebRTC.

The program itself is not in git: ``make mediamtx`` downloads the right version and verifies its
checksum. The settings are in ``mediamtx.yml`` next to this file.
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

PUBLISH_URL = f"rtsp://{_RTSP}/{_STREAM}"  # the camera sends video here
PLAYER_URL = f"http://{_HTTP}/{_STREAM}"  # the viewer opens this page


def _answers(address: str) -> bool:
    host, port = address.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=1).close()
    except OSError:
        return False
    return True


class MediaMTX:
    """Runs while ``with`` is open; the body starts when the server is already answering."""

    def __init__(self, program: Path) -> None:
        self._program = program
        self._server = Background([str(program), str(CONFIG)])

    @property
    def log(self) -> str:
        """The server output, available after it has stopped."""
        return self._server.log

    def check(self) -> None:
        """RuntimeError with the server output if it has exited."""
        self._server.check()

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + START_S
        while not _answers(_HTTP):
            self.check()
            if time.monotonic() > deadline:
                raise RuntimeError(f"no answer from MediaMTX on {_HTTP} for {START_S} s")
            time.sleep(0.05)

    def __enter__(self) -> MediaMTX:
        if not self._program.is_file():
            raise RuntimeError(f"{self._program} not found, download MediaMTX: make mediamtx")
        for address in (_RTSP, _HTTP):  # otherwise somebody else's server would pass for ours
            if _answers(address):
                raise RuntimeError(f"address {address} is taken: is another video server running?")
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
