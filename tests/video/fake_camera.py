"""A camera without hardware: the same HTTP API for settings, restart and update, and faults.

The hardware tests are run against it to see that they pass a good camera and catch a bad one.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

PASSWORD, WIFI = "secret-password", "home-wifi"
DOWN_S, CONFIRM_S = 0.3, 1.5
MODES = [(800, 640, 50), (800, 800, 50), (1280, 960, 45)]
RANGES = {"brightness": (-128, 0, 127), "contrast": (0, 128, 255), "saturation": (0, 128, 255)}
RANGES["hue"] = (0, 0, 359)
DEFAULTS = {
    "mode": {"width": 800, "height": 800, "fps": 50},
    "quality": 90,
    "vflip": True,
    "hmirror": True,
    "fixed_color": True,
    **{name: default for name, (_, default, _) in RANGES.items()},
}


def make_firmware(built: bytes = b"07:48:24") -> bytes:
    head = bytes(32) + b"\x32\x54\xcd\xab" + bytes(12) + b"1.2.1".ljust(32, b"\0")
    head += b"p4-camera".ljust(32, b"\0") + built.ljust(16, b"\0") + b"Dec  8 2026".ljust(16, b"\0")
    return head + bytes(range(256)) * 400


class FakeCamera(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, fault: str | None) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.fault = fault
        self.settings = json.loads(json.dumps(DEFAULTS))
        self.shot = self.settings  # what the sensor really gives
        self.slot, self.trial, self.recording = "ota_0", False, False
        self.reset, self.booted = "power_on", time.monotonic() - 100

    def restart(self, slot: str | None = None) -> None:
        """Goes down for a moment; with ``slot`` it starts the new firmware from there."""
        if slot:
            self.slot, self.trial = slot, True
        elif self.on_trial() and self.fault != "no rollback":
            self.slot, self.trial = other(self.slot), False
        if self.fault == "forgets settings":
            self.settings = json.loads(json.dumps(DEFAULTS))
        self.shot = self.settings
        self.reset, self.booted = "restart", time.monotonic() + DOWN_S

    def on_trial(self) -> bool:
        confirmed = time.monotonic() - self.booted > CONFIRM_S and self.fault != "never confirms"
        self.trial = self.trial and not confirmed
        return self.trial

    def change(self, wanted: dict) -> str | None:
        """Returns the reason for a refusal."""
        new = self.settings | {k: RANGES[k][1] if v is None else v for k, v in wanted.items()}
        if self.fault == "cuts numbers to a byte":
            new["quality"] &= 0xFF
        if "mode" in wanted:
            size = wanted["mode"].get("width"), wanted["mode"].get("height")
            found = [m for m in MODES if m[:2] == size]
            if not found:
                return "unknown mode"
            new["mode"] = dict(zip(("width", "height", "fps"), found[0], strict=True))
        if self.fault == "applies a refused request":
            self.shot = new | {"quality": 90}
        in_range = all(low <= new[name] <= high for name, (low, _, high) in RANGES.items())
        if not in_range or not 1 <= new["quality"] <= 100:
            return "value out of range"
        self.settings = self.shot = new
        return None

    def jpeg(self) -> bytes:
        shot, mode = self.shot, self.shot["mode"]
        rows, columns = np.mgrid[0 : mode["height"], 0 : mode["width"]]
        picture = np.dstack([columns // 6, rows // 6, (columns * rows) // 5000]).astype(np.uint8)
        picture[:300, :200] = 255  # a corner that shows how the picture is turned
        if not shot["fixed_color"] and shot["saturation"] == 0:
            picture[:] = picture.mean(axis=2, keepdims=True)
        if shot["vflip"] and self.fault != "ignores vflip":
            picture = picture[::-1]
        if shot["hmirror"]:
            picture = picture[:, ::-1]
        quality = [cv2.IMWRITE_JPEG_QUALITY, shot["quality"]]
        return cv2.imencode(".jpg", np.ascontiguousarray(picture), quality)[1].tobytes()


def other(slot: str) -> str:
    return "ota_1" if slot == "ota_0" else "ota_0"


class Handler(BaseHTTPRequestHandler):
    server: FakeCamera

    def log_message(self, *_) -> None:
        pass

    def answer(self, value: dict | bytes, code: int = 200) -> None:
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        camera = self.server
        if time.monotonic() < camera.booted:
            return  # it is restarting: the connection closes without an answer
        if self.path == "/capture":
            self.answer(camera.jpeg())
        elif self.path == "/api/settings":
            self.answer(self.settings())
        elif self.path.startswith("/api/frames"):
            self.answer({"running": True})
        else:
            fw = {"version": "1.2.1", "built": "08.12.2026 07:48", "slot": camera.slot}
            self.answer(
                {
                    "uptime_s": int(time.monotonic() - camera.booted),
                    "reset": camera.reset,
                    "fw": fw | {"trial": camera.on_trial()},
                    "stream": {"clients": 0},
                    "model": {"self_test": camera.fault != "counts models wrong"},
                    "record": {"recording": camera.recording},
                    "net": {"wifi": {"ssid": WIFI, "ip": "192.168.1.50"}},
                }
            )

    def settings(self) -> dict:
        now = dict(self.server.settings)
        controls = {
            name: {"supported": True, "default": default, "value": now.pop(name)}
            for name, (_, default, _) in RANGES.items()
        }
        modes = [dict(zip(("width", "height", "fps"), mode, strict=True)) for mode in MODES]
        return now | {"controls": controls, "modes": modes}

    def do_POST(self) -> None:
        camera = self.server
        if time.monotonic() < camera.booted:
            return
        length = int(self.headers["Content-Length"])
        body = self.rfile.read(length)
        if len(body) < length:
            return  # the upload broke off
        if self.path == "/api/restart":
            self.answer({"restarting": True})
            camera.restart()
        elif self.path == "/api/ota":
            self.update(body)
        elif self.path == "/api/settings":
            try:
                error = camera.change(json.loads(body))
            except ValueError:
                error = "invalid JSON"
            self.answer({"error": error} if error else self.settings(), 400 if error else 200)
        else:
            self.answer({})  # the TestCard opens a screen

    def update(self, body: bytes) -> None:
        camera, good = self.server, make_firmware()
        if self.headers["X-OTA-Password"] != PASSWORD:
            self.answer({"error": "wrong password"}, 403)
        elif body[80:112] != good[80:112]:
            self.answer({"error": "not our firmware"}, 400)
        elif body != good and camera.fault != "takes a damaged file":
            self.answer({"error": "the file is damaged"}, 500)
        else:
            self.answer({"version": "1.2.1", "restarting": True})
            camera.restart(other(camera.slot))


@contextmanager
def fake_camera(fault: str | None = None) -> Iterator[FakeCamera]:
    with FakeCamera(fault) as camera:
        threading.Thread(target=camera.serve_forever, daemon=True).start()
        yield camera
        camera.shutdown()
