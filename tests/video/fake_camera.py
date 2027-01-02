"""A camera without hardware: the same HTTP API for settings, restart and update, and faults.

The hardware tests are run against it to see that they pass a good camera and catch a bad one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import cv2
import numpy as np

from stand.detection import model
from stand.video.camera import TEST_MODEL
from stand.video.test_detect import SIGN
from stand.video.test_model_slots import crashing, wrong_answer
from stand.video.test_search import LISTENERS, NOBODY, PERSON

CHIP = model.read()[model.CURRENT].chip
TINY = TEST_MODEL.read_bytes()
PASSWORD, WIFI = "secret-password", "home-wifi"
PAGE_PASSWORD = "page:password"
BASIC = "Basic " + base64.b64encode(f"camera:{PAGE_PASSWORD}".encode()).decode()
TESTCARD = ("/api/screen", "/api/show", "/api/images", "/api/frames")  # it has no password
DOWN_S, CONFIRM_S = 0.3, 1.5
DRAW_S = 0.06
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
        self.builds = {"ota_0": "08.12.2026 07:48"}  # when the firmware in each slot was built
        self.locked = False  # the page has a password, since 1.9.0
        self.guards: bool | None = None  # None: the firmware has no guard, as before 1.8.0
        self.reset, self.booted = "power_on", time.monotonic() - 100
        real = slot("yolo", b"EDL2 a real model")
        self.models = [real | {"sha256": CHIP.sha256, "answer": CHIP.answer}, None]
        self.files, self.active = [b"", b""], 0
        self.answers = self.loads = self.frame_id = 0
        self.frame: np.ndarray | None = None  # BGR, the one that the model saw last
        self.video = threading.Event()
        self.video.set()
        self.session, self.news = 1, threading.Condition()
        self.events: list[dict] = []
        self.listeners: list[int] = []
        self.searches, self.searched_from, self.seen = False, 0.0, NOBODY
        self.connections, self.breaks_at = 0, None  # breaks_at: number of an event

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
        self.session, self.events = self.session + 1, []
        self.searches = self.searches and self.fault == "searches after a restart"
        self.guards = None if self.guards is None else True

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

    def picture(self) -> np.ndarray:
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
        return np.ascontiguousarray(picture)

    def jpeg(self) -> bytes:
        quality = [cv2.IMWRITE_JPEG_QUALITY, self.shot["quality"]]
        return cv2.imencode(".jpg", self.picture(), quality)[1].tobytes()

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

    def capture(self, query: dict) -> tuple[dict, bytes, int]:
        """The answer, the raw numbers of the model and the code."""
        frame, self.frame_id = self.picture(), self.frame_id + 3
        height, width = frame.shape[:2]
        x, y, w, h = (int(query.get(k, -1)) for k in "xywh") if query else (0, 0, width, height)
        wide = x + w > width and self.fault != "takes a part that sticks out"
        if wide or x < 0 or y < 0 or y + h > height or min(w, h) < 32:
            return {"error": "x, y, w and h: a part of the frame"}, b"", 400
        if self.fault == "video stops for the model":
            self.video.clear()
            time.sleep(1.2)
            self.video.set()
        self.frame = frame[::-1] if self.fault == "gives another frame" else frame
        colours = cv2.cvtColor(frame[max(y, 0) :][:h, max(x, 0) :][:, :w], cv2.COLOR_BGR2RGB)
        numbers = numbers_of((colours & (0xF8, 0xFC, 0xF8)).astype(np.uint8).tobytes())
        left, top, right, bottom = SIGN
        box = [left + x, top + y, right + x, bottom + y]
        facts = {"frame_id": self.frame_id, "camera_us": self.frame_id * 29_000}
        facts |= {"width": width, "height": height, "part": [x, y, w, h]}
        found = [{"class": "stop sign", "score": 0.9, "box": box}]
        return facts | {"detections": found}, numbers, 200

    def search(self) -> dict:
        frames = int((time.monotonic() - self.searched_from) / 0.05) if self.searches else 0
        if self.fault == "stops the search with the mode" and self.settings["mode"]["fps"] == 45:
            frames = 0
        return {
            "on": self.searches,
            "person": self.searches and self.seen == PERSON,
            "frames": frames,
            "errors": 0,
            "rule": {"class": "person", "score": 0.5, "gone_after": 2},
            "period_ms": 610.5,
            **self.journal(),
        }

    def turn_search(self, wanted: object) -> tuple[dict, int]:
        on = wanted.get("on") if isinstance(wanted, dict) else None
        if on is not True and on is not False:
            if on == 1 and self.fault == "takes a number for true":
                return self.search(), 200
            return {"error": "on: true or false"}, 400
        if on and not self.searches:
            self.searched_from = time.monotonic()
        self.searches = on
        return self.search(), 200

    def journal(self) -> dict:
        last = len(self.events)
        facts = {"session": self.session, "first": min(last, 1), "last": last}
        return facts | {"on": self.searches, "camera_us": self.clock_us()}

    def clock_us(self) -> int:
        """Since the start of the camera, as on the real one."""
        return int((time.monotonic() - self.booted) * 1e6)

    def show(self, picture: str) -> None:
        """The TestCard opens another picture."""
        with self.news:
            came = picture == PERSON
            if self.searches and came != (self.seen == PERSON):
                number = len(self.events) + 1
                event = {"event": "appeared" if came else "gone", "class": "person"}
                event |= {"score": 0.92 if came else 0.0, "frame_us": self.clock_us() - 480}
                event |= {"event_us": self.clock_us()}
                twice = came and self.fault == "reports a person twice"
                self.events += [{"n": number + i} | event for i in range(1 + twice)]
                self.news.notify_all()
            self.seen = picture

    def raw_frame(self) -> bytes:
        b, g, r = self.frame.astype(np.uint16).transpose(2, 0, 1)
        return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).astype("<u2").tobytes()


def numbers_of(rgb: bytes) -> bytes:
    """Instead of the raw numbers of a model: another picture gives other ones."""
    return hashlib.sha256(rgb).digest()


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

    def stranger(self) -> bool:
        """Refuses a request without the password."""
        known = self.headers["Authorization"] == BASIC or self.path.startswith(TESTCARD)
        if known or not self.server.locked:
            return False
        self.answer({"error": "the password of the camera page is needed"}, 401)
        return True

    def do_GET(self) -> None:
        camera = self.server
        if time.monotonic() < camera.booted:
            return  # it is restarting: the connection closes without an answer
        if self.stranger():
            return
        if self.path == "/capture":
            self.answer(camera.jpeg())
        elif self.path == "/api/settings":
            self.answer(self.settings())
        elif self.path == "/api/model":
            self.answer(camera.model_state())
        elif self.path == "/stream":
            self.stream()
        elif self.path == "/api/detect":
            self.answer(camera.search())
        elif self.path.startswith("/api/detect/events"):
            self.events(dict(parse_qsl(urlsplit(self.path).query)))
        elif self.path.startswith("/api/images"):
            self.answer({"images": [{"name": PERSON, "bytes": 1}]})
        elif self.path.startswith("/api/detect/frame") and camera.searches:
            self.answer({"error": "the camera is looking for people"}, 409)
        elif self.path.startswith("/api/detect/frame"):
            wanted = self.path.partition("id=")[2]
            kept = camera.fault == "gives any frame" or wanted == str(camera.frame_id)
            self.answer(*((camera.raw_frame(),) if kept else ({"error": "no such frame"}, 404)))
        elif self.path.startswith("/api/frames"):
            self.answer({"running": True})
        else:
            if camera.fault == "crashes on trial" and camera.on_trial():
                camera.restart()
            fw = {"version": "1.2.1", "built": camera.builds[camera.slot], "slot": camera.slot}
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
                | ({} if camera.guards is None else {"guard": {"on": camera.guards}})
            )

    def with_numbers(self, value: dict, numbers: bytes, code: int, raw: object) -> None:
        self.answer(json.dumps(value).encode() + b"\n" + numbers if raw else value, code)

    def stream(self) -> None:
        jpeg = self.server.jpeg()
        self.send_response(200)
        self.end_headers()
        with suppress(OSError):  # the viewer has left
            for n in range(1, 1000):
                self.server.video.wait()
                taken = self.server.clock_us()
                head = f"Content-Length: {len(jpeg)}\r\nX-Seq: {n}\r\nX-Timestamp-Us: {taken}"
                self.wfile.write(f"\r\n--frame\r\n{head}\r\n\r\n".encode() + jpeg)
                time.sleep(0.03)

    def events(self, query: dict) -> None:
        camera, me = self.server, id(self)
        if not query["after"].isdigit():
            self.answer({"error": "after: the number of an event"}, 400)
            return
        sent, wait = int(query["after"]), query.get("wait") != "0"
        self.send_response(200)
        self.end_headers()
        with suppress(OSError), camera.news:
            if wait:
                camera.connections += 1
                camera.listeners.append(me)
                if camera.fault != "keeps every listener":
                    del camera.listeners[:-LISTENERS]
                camera.news.notify_all()
            self.line(camera.journal())
            while True:
                kept = camera.fault != "keeps no journal" or wait
                for event in camera.events[sent:] if kept else []:
                    if wait and event["n"] == camera.breaks_at:
                        camera.breaks_at = None
                        return  # the connection breaks off, the event does not arrive
                    self.line(event)
                    sent = event["n"]
                if not wait or me not in camera.listeners:
                    break
                if not camera.news.wait(0.5):
                    self.line(camera.journal())

    def line(self, value: dict) -> None:
        self.wfile.write(json.dumps(value).encode() + b"\n")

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
        if self.stranger():
            return
        path, query = urlsplit(self.path).path, dict(parse_qsl(urlsplit(self.path).query))
        if path == "/api/model":
            if self.headers["X-OTA-Password"] != PASSWORD:
                self.answer({"error": "wrong password"}, 403)
            else:
                self.model(*camera.take_model(query, body, length))
            return
        if len(body) < length:
            return  # the upload broke off
        if camera.guards and path.startswith(("/api/detect", "/api/model/activate")):
            self.answer({"error": "the camera is on guard, turn the guard off first"}, 409)
        elif self.path == "/api/guard" and camera.guards is not None:
            if camera.fault != "stays on guard":
                camera.guards = json.loads(body)["on"]
            self.answer({"on": camera.guards})
        elif self.path == "/api/restart":
            self.answer({"restarting": True})
            camera.restart()
        elif self.path == "/api/ota":
            self.update(body)
        elif path == "/api/model/activate":
            if done := camera.activate(int(query["slot"])):
                self.model(*done)
        elif path == "/api/detect/image":
            value, code = camera.detect(query, body)
            self.with_numbers(value, numbers_of(body), code, "raw" in query)
        elif self.path == "/api/detect":
            try:
                wanted = json.loads(body)
            except ValueError:
                wanted = None
            self.answer(*camera.turn_search(wanted))
        elif camera.searches and "/api/detect" in path and camera.fault != "gives the model to all":
            self.answer({"error": "the camera is looking for people"}, 409)
        elif path == "/api/screen":
            camera.show(query["name"])
            self.answer({})
        elif path == "/api/show":
            name = query["name"]
            time.sleep(DRAW_S / 2)  # the camera sees the picture while it is being drawn
            camera.show(PERSON if name.startswith("person") else NOBODY)
            time.sleep(DRAW_S / 2)
            self.answer({"sent": True, "picture": name})
        elif path == "/api/detect/capture":
            raw = query.pop("raw", None)
            self.with_numbers(*camera.capture(query), raw)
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
            camera.builds[other(camera.slot)] = "08.12.2026 07:48"
            camera.restart(other(camera.slot))


@contextmanager
def fake_camera(fault: str | None = None) -> Iterator[FakeCamera]:
    with FakeCamera(fault) as camera:
        threading.Thread(target=camera.serve_forever, daemon=True).start()
        yield camera
        camera.shutdown()
