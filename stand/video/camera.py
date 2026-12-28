"""The camera over its HTTP API, for the hardware tests: settings, a picture, restart, update."""

from __future__ import annotations

import json
import socket
import time
import urllib.request
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit

import cv2
import numpy as np

TIMEOUT_S = 10
UPLOAD_TIMEOUT_S = 60
SETTLE_S = 0.3  # frames taken before the change are still on their way
BOOT_S = 60  # usually 14 s

# Every setting differs from the default of the firmware: a camera that forgot them cannot pass.
NOT_DEFAULT = {
    "mode": {"width": 1280, "height": 960, "fps": 45},
    "quality": 55,
    "vflip": False,
    "hmirror": False,
    "fixed_color": False,
    "brightness": 10,
    "contrast": 100,
    "saturation": 90,
    "hue": 20,
}


@dataclass(frozen=True)
class Camera:
    url: str

    def call(
        self,
        path: str,
        body: Mapping[str, Any] | bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float = TIMEOUT_S,
    ) -> tuple[int, dict[str, Any]]:
        """The code and the answer. A refusal (4xx, 5xx) is an answer too, not an exception."""
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data, dict(headers or {}))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.load(response)
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def status(self, timeout: float = TIMEOUT_S) -> dict[str, Any]:
        return self.call("/api/status", timeout=timeout)[1]

    def settings(self) -> dict[str, Any]:
        """The settings in the form in which the camera takes them back; None is the default."""
        now = self.call("/api/settings")[1]
        names = ("mode", "quality", "vflip", "hmirror", "fixed_color")
        controls = {
            name: None if control["value"] == control["default"] else control["value"]
            for name, control in now["controls"].items()
            if control["supported"]
        }
        return {name: now[name] for name in names} | controls

    def change(self, wanted: Mapping[str, Any]) -> None:
        code, answer = self.call("/api/settings", wanted)
        assert code == 200, f"the camera refused {json.dumps(wanted)}: {code}, {answer}"
        now = self.settings()
        assert {name: now[name] for name in wanted} == wanted
        time.sleep(SETTLE_S)

    def jpeg(self) -> bytes:
        with urllib.request.urlopen(f"{self.url}/capture", timeout=TIMEOUT_S) as response:
            return response.read()

    def picture(self) -> np.ndarray:
        picture = cv2.imdecode(np.frombuffer(self.jpeg(), np.uint8), cv2.IMREAD_COLOR)
        assert picture is not None, "the camera sent a damaged JPEG"
        return picture

    def picture_size(self) -> tuple[int, int]:
        """Width and height of a real frame, not what the settings say."""
        height, width = self.picture().shape[:2]
        return width, height

    def restart(self) -> float:
        """Asks for a restart. Returns the time of the request for :meth:`wait_boot`."""
        code, answer = self.call("/api/restart", b"")
        assert code == 200, f"the camera refused to restart: {code}, {answer}"
        return time.monotonic()

    def wait_boot(self, since: float) -> tuple[dict[str, Any], float]:
        """The first status after a restart asked at ``since``, and how many seconds it took."""
        while (waited := time.monotonic() - since) < BOOT_S:
            with suppress(OSError, HTTPException, ValueError):
                status = self.status(timeout=1)
                # Until the camera goes down it answers with the old, longer uptime.
                if status["uptime_s"] < waited:
                    return status, waited
            time.sleep(0.2)
        raise AssertionError(f"the camera did not come back within {BOOT_S} s")

    def upload(self, firmware: bytes, password: str) -> tuple[int, dict[str, Any]]:
        headers = {"X-OTA-Password": password, "Content-Type": "application/octet-stream"}
        return self.call("/api/ota", firmware, headers, UPLOAD_TIMEOUT_S)

    def break_upload(self, firmware: bytes, password: str, sent: int) -> None:
        """Starts an update and hangs up after ``sent`` bytes."""
        address = urlsplit(self.url)
        head = (
            f"POST /api/ota HTTP/1.1\r\nHost: {address.hostname}\r\n"
            f"X-OTA-Password: {password}\r\nContent-Length: {len(firmware)}\r\n\r\n"
        )
        with socket.create_connection((address.hostname, address.port), TIMEOUT_S) as connection:
            connection.sendall(head.encode() + firmware[:sent])
