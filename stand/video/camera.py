"""The camera over its HTTP API, for the hardware tests: settings, a picture, restart, update.

Every request and its answer get into the log of the test.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import socket
import time
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit

import cv2
import numpy as np

log = logging.getLogger(__name__)

TIMEOUT_S = 10
UPLOAD_TIMEOUT_S = 60
GUARD_TIMEOUT_S = 30  # the guard first ends its video
SETTLE_S = 0.3  # frames taken before the change are still on their way
BOOT_S = 60  # usually 14 s

# A tiny model of Espressif, MIT. The stand has its own copy and needs no firmware project for it.
TEST_MODEL = Path(__file__).resolve().parents[1] / "common" / "models" / "selftest.espdl"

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


def _sent(body: bytes | None) -> str:
    if not body:
        return ""
    return f" <{len(body)} bytes>" if len(body) > 1000 else f" {body.decode(errors='replace')}"


def _short(answer: Mapping[str, Any]) -> str:
    """The part of the answer for the log.

    Not the whole status: it has the name of the Wi-Fi network and addresses, and the logs of the
    runs are committed to a public repository. The settings go without their ranges.
    """
    if "fw" in answer:
        answer = {name: answer[name] for name in ("uptime_s", "reset", "fw") if name in answer}
    elif "controls" in answer:
        values = {name: control.get("value") for name, control in answer["controls"].items()}
        answer = {k: v for k, v in answer.items() if k not in ("controls", "modes")} | values
    return json.dumps(answer, ensure_ascii=False)


def model_path(slot: int, name: str, model: bytes, answer: str | None = None) -> str:
    """Where to upload a model. The camera needs its checksum: the file has none inside. ``answer``:
    what it must answer to the test picture, otherwise the camera refuses to run it."""
    path = f"/api/model?slot={slot}&name={name}&sha256={hashlib.sha256(model).hexdigest()}"
    return f"{path}&answer={answer}" if answer else path


def update_password(firmware: Path) -> str:
    """The password for uploads, from the firmware project: it is not in git."""
    secrets = firmware / "main" / "secrets.h"
    if not secrets.exists():
        raise RuntimeError(f"needs {secrets}")
    found = re.search(r'^#define OTA_PASSWORD\s+"(.+?)"', secrets.read_text("utf-8"), re.M)
    if not found:
        raise RuntimeError(f"no OTA_PASSWORD in {secrets}: uploads over the network are off")
    return found[1]


def detect_path(width: int, height: int) -> str:
    return f"/api/detect/image?w={width}&h={height}"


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
        # The headers do not get into the log: the password of the update is there.
        asked = f"{'GET' if data is None else 'POST'} {path}{_sent(data)}"
        try:
            code, answer = self._ask(path, data, headers, timeout)
        except (OSError, HTTPException, ValueError) as e:
            log.error("%s → no answer: %r", asked, e)
            raise
        log.info("%s → %d %s", asked, code, _short(answer))
        return code, answer

    def _ask(
        self, path: str, data: bytes | None, headers: Mapping[str, str] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        request = urllib.request.Request(self.url + path, data, dict(headers or {}))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.load(response)
        except HTTPError as e:
            return e.code, json.loads(e.read())

    def data(self, path: str, body: bytes | None = None) -> bytes:
        """An answer that is not only JSON: raw numbers of the model, a frame."""
        with urllib.request.urlopen(self.url + path, body, timeout=UPLOAD_TIMEOUT_S) as response:
            answer = response.read()
        asked = f"{'GET' if body is None else 'POST'} {path}{_sent(body)}"
        log.info("%s → %d bytes", asked, len(answer))
        return answer

    def status(self) -> dict[str, Any]:
        return self.call("/api/status")[1]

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
            jpeg = response.read()
        log.info("GET /capture → JPEG, %d bytes", len(jpeg))
        return jpeg

    def picture(self) -> np.ndarray:
        picture = cv2.imdecode(np.frombuffer(self.jpeg(), np.uint8), cv2.IMREAD_COLOR)
        assert picture is not None, "the camera sent a damaged JPEG"
        return picture

    def picture_size(self) -> tuple[int, int]:
        """Width and height of a real frame, not what the settings say."""
        height, width = self.picture().shape[:2]
        log.info("the picture is %d×%d", width, height)
        return width, height

    def on_guard(self) -> bool | None:
        """None: the firmware has no guard, it is older than 1.8.0."""
        return self.status().get("guard", {}).get("on")

    def guard(self, on: bool) -> None:
        """The guard keeps the model busy. After every restart it is on again."""
        if self.on_guard() in (None, on):
            return
        code, answer = self.call("/api/guard", {"on": on}, timeout=GUARD_TIMEOUT_S)
        if (code, answer.get("on")) != (200, on):
            raise RuntimeError(f"the guard did not turn {'on' if on else 'off'}: {code}, {answer}")

    def restart(self) -> float:
        """Asks for a restart. Returns the time of the request for :meth:`wait_boot`."""
        code, answer = self.call("/api/restart", b"")
        assert code == 200, f"the camera refused to restart: {code}, {answer}"
        return time.monotonic()

    def wait_boot(self, since: float) -> tuple[dict[str, Any], float]:
        """The first status after a restart asked at ``since``, and how many seconds it took."""
        log.info("waiting until the camera comes back")
        while (waited := time.monotonic() - since) < BOOT_S:
            with suppress(OSError, HTTPException, ValueError):
                # Past the log: there are dozens of these requests, and most have no answer.
                status = self._ask("/api/status", None, None, timeout=1)[1]
                # Until the camera goes down it answers with the old, longer uptime.
                if status["uptime_s"] < waited:
                    log.info("came back after %.1f s: %s", waited, _short(status))
                    return status, waited
            time.sleep(0.2)
        raise AssertionError(f"the camera did not come back within {BOOT_S} s")

    def upload(self, firmware: bytes, password: str) -> tuple[int, dict[str, Any]]:
        headers = {"X-OTA-Password": password, "Content-Type": "application/octet-stream"}
        return self.call("/api/ota", firmware, headers, UPLOAD_TIMEOUT_S)

    def events(self, after: int, wait: bool = True) -> Iterator[dict[str, Any]]:
        """The lines of the journal: first about the journal itself, then the events after this
        number. With ``wait`` new events follow, and a line without ``n`` if there are none for 5 s.
        """
        path = f"/api/detect/events?after={after}&wait={int(wait)}"
        with urllib.request.urlopen(self.url + path, timeout=TIMEOUT_S) as response:
            for line in response:
                log.info("GET %s → %s", path, line.decode().strip())
                yield json.loads(line)

    def models(self) -> dict[str, Any]:
        """Both model slots and which one is active, without the load time: it always differs."""
        code, answer = self.call("/api/model")
        assert code == 200, f"no model slots: {code}, {answer}"
        (answer.get("running") or {}).pop("load_ms", None)
        return answer

    def upload_model(self, path: str, model: bytes, password: str) -> tuple[int, dict[str, Any]]:
        """``path`` is from :func:`model_path`."""
        headers = {"X-OTA-Password": password, "Content-Type": "application/octet-stream"}
        return self.call(path, model, headers, UPLOAD_TIMEOUT_S)

    def activate(self, slot: int) -> tuple[int, dict[str, Any]]:
        return self.call(f"/api/model/activate?slot={slot}", b"")

    def break_upload(
        self, firmware: bytes, password: str, sent: int, path: str = "/api/ota"
    ) -> None:
        """Starts an update and hangs up after ``sent`` bytes."""
        address = urlsplit(self.url)
        head = (
            f"POST {path} HTTP/1.1\r\nHost: {address.hostname}\r\n"
            f"X-OTA-Password: {password}\r\nContent-Length: {len(firmware)}\r\n\r\n"
        )
        with socket.create_connection((address.hostname, address.port), TIMEOUT_S) as connection:
            connection.sendall(head.encode() + firmware[:sent])
        log.info("POST %s <%d bytes> → hung up after %d", path, len(firmware), sent)
