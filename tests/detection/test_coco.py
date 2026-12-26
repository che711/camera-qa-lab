import hashlib
import json
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np
import pytest

from stand.detection import coco


def jpeg(w: int, h: int) -> bytes:
    return cv2.imencode(".jpg", np.full((h, w, 3), 128, np.uint8))[1].tobytes()


def test_list_is_valid():
    names = coco.read_list()
    assert Counter(name.split("-")[0] for name in names) == dict.fromkeys(
        ("cat", "dog", "car", "person"), 30
    )
    assert len({coco.coco_id(name) for name in names}) == 120
    # 31 символ — предел имени на плате: IMAGE_NAME_SIZE в app.h
    assert all(coco.OUR_NAME.fullmatch(name) and len(name) <= 31 for name in names)
    assert all(len(bytes.fromhex(sha)) == 32 for sha in names.values())


@pytest.mark.parametrize(
    ("size", "expected"),
    [((640, 480), (320, 240)), ((480, 640), (276, 368)), ((200, 100), (320, 160))],
)
def test_picture_fits_visible_part(size, expected):
    data = coco.for_screen(jpeg(*size))
    h, w = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).shape[:2]
    assert (w, h) == expected
    assert b"\xff\xc0" in data  # обычный JPEG: прогрессивный плата не читает


def test_wrong_download_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(coco, "_request", lambda url: b"other")
    with pytest.raises(RuntimeError, match="сумма"):
        coco.original("cat-7", hashlib.sha256(b"right").hexdigest(), tmp_path)
    assert not list(tmp_path.iterdir())


def test_download_goes_to_cache(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(coco, "_request", lambda url: calls.append(url) or b"right")
    for _ in range(2):
        assert coco.original("cat-7", hashlib.sha256(b"right").hexdigest(), tmp_path) == b"right"
    assert calls == ["http://images.cocodataset.org/val2017/000000000007.jpg"]


@pytest.fixture
def board():
    """TestCard: хранит картинки в словаре и отвечает как net.cpp."""
    files: dict[str, bytes] = {}

    class Handler(BaseHTTPRequestHandler):
        def reply(self, answer):
            body = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def name(self):
            return parse_qs(urlparse(self.path).query)["name"][0]

        def do_GET(self):
            self.reply({"images": [{"name": n, "bytes": len(b)} for n, b in files.items()]})

        def do_POST(self):
            files[self.name()] = self.rfile.read(int(self.headers["Content-Length"]))
            self.reply({})

        def do_DELETE(self):
            del files[self.name()]
            self.reply({})

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", files
    server.shutdown()


def test_sync_sends_only_what_changed(board):
    url, files = board
    files.update({"cat-1": b"same", "dog-2": b"old", "car-person-3": b"gone", "my-photo": b"mine"})
    pictures = {"cat-1": b"same", "dog-2": b"longer", "person-4": b"new"}
    assert coco.sync(url, pictures) == (2, 1)
    assert files == {**pictures, "my-photo": b"mine"}
    assert coco.sync(url, pictures) == (0, 0)
