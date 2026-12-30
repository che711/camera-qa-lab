"""A camera without hardware: the same HTTP API for settings, restart and update, and faults.

The hardware tests are run against it to see that they pass a good camera and catch a bad one.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import cv2
import numpy as np

from stand.detection import model
from stand.video.test_detect import SIGN
from stand.video.test_model_slots import FILE, crashing, wrong_answer

CHIP = model.read()[model.CURRENT].chip
TINY = FILE.read_bytes()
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
        real = slot("yolo", b"EDL2 a real model")
        self.models = [real | {"sha256": CHIP.sha256, "answer": CHIP.answer}, None]
        self.files, self.active = [b"", b""], 0
        self.answers = self.loads = 0

    def restart(self, slot: str | None = None) -> None:
        """Goes down for a moment; with ``slot`` it starts the new firmware from there."""
        if slot:
            self.slot, self.trial = slot, True
        elif self.on_trial() and self.fault != "no rollback":
            self.slot, self.trial = other(self.slot), False
        if self.fault == "forgets settings":
            self.settings = json.loads(json.dumps(DEFAULTS))
        if self.fault == "forgets the active model":
            self.active = 0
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

    def take_model(self, wanted: dict, body: bytes, length: int) -> tuple[str | None, int]:
        """The reason for a refusal or None, and the code of the answer."""
        number = int(wanted["slot"])
        if number not in (0, 1):
            return "slot must be 0 or 1", 400
        if number == self.active and self.fault != "writes over the active model":
            return "this slot is active", 409
        if not body.startswith(b"EDL2"):
            return "not a model", 400
        new = slot(wanted["name"], body)
        whole = len(body) == length and new["sha256"] == wanted["sha256"]
        if whole or self.fault == "keeps half of a model":
            self.models[number], self.files[number] = new, body
            return None, 200
        self.models[number] = None
        return "the file is damaged", 400

    def activate(self, number: int) -> tuple[str | None, int] | None:
        """None: the camera crashed and does not answer."""
        if not self.models[number]:
            return "this slot is empty", 409
        if self.files[number] == crashing(TINY):
            self.restart()
            self.reset = "crash"
            self.models[number]["crashed"] = True
            if self.fault == "stays with the model that crashed it":
                self.active = number
            return None
        if self.files[number] == wrong_answer(TINY) and self.fault != "believes any model":
            return "the model gives a wrong answer to the test inside its file", 409
        self.active = number
        return None, 200

    def model_state(self) -> dict:
        now = self.models[self.active]
        dead = now["crashed"]
        answer = "0" * 64 if self.fault == "another answer of the model" else now["answer"]
        self.loads += 1
        running = {"detector": bool(answer), "self_test": True, "answer": answer}
        running["load_ms"] = 960 + self.loads  # a little different every time
        return {
            "active": self.active,
            "running": None if dead else running,
            "problem": "the camera crashed or hung on this model" if dead else None,
            "slots": self.models,
        }

    def detect(self, query: dict, body: bytes) -> tuple[dict, int]:
        width, height = int(query.get("w", 0)), int(query.get("h", 0))
        smallest = 1 if self.fault == "takes a tiny picture" else 32
        if min(width, height) < smallest or max(width, height) > 1920:
            return {"error": "w and h: from 32 to 1920"}, 400
        if width * height > 1920 * 1080:
            return {"error": "the picture is bigger than 1920x1080"}, 400
        if len(body) != width * height * 3:
            return {"error": "the body must be w * h * 3 bytes"}, 400
        self.answers += 1
        score = 0.9 - 0.1 * self.answers if self.fault == "never answers twice alike" else 0.9
        found = [{"class": "stop sign", "score": score, "box": list(SIGN)}]
        if np.ptp(np.frombuffer(body, np.uint8)) < 20:  # almost grey: the sign is hardly seen
            found[0]["score"] = 0.27
            if self.fault == "rounds the certainty limit":
                found = []
        return {"ms": {"pre": 5.6, "infer": 467.2, "post": 5.5}, "detections": found}, 200


def slot(name: str, body: bytes) -> dict:
    sha256 = hashlib.sha256(body).hexdigest()
    kept = {"name": name, "bytes": len(body), "sha256": sha256}
    return kept | {"answer": None, "ok": True, "crashed": False}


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
        elif self.path == "/api/model":
            self.answer(camera.model_state())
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
        path, query = urlsplit(self.path).path, dict(parse_qsl(urlsplit(self.path).query))
        if path == "/api/model":
            if self.headers["X-OTA-Password"] != PASSWORD:
                self.answer({"error": "wrong password"}, 403)
            else:
                self.model(*camera.take_model(query, body, length))
            return
        if len(body) < length:
            return  # the upload broke off
        if self.path == "/api/restart":
            self.answer({"restarting": True})
            camera.restart()
        elif self.path == "/api/ota":
            self.update(body)
        elif path == "/api/model/activate":
            if done := camera.activate(int(query["slot"])):
                self.model(*done)
        elif path == "/api/detect/image":
            self.answer(*camera.detect(query, body))
        elif self.path == "/api/settings":
            try:
                error = camera.change(json.loads(body))
            except ValueError:
                error = "invalid JSON"
            self.answer({"error": error} if error else self.settings(), 400 if error else 200)
        else:
            self.answer({})  # the TestCard opens a screen

    def model(self, error: str | None, code: int) -> None:
        self.answer({"error": error} if error else self.server.model_state(), code)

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
