import hashlib
import json
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np
import pytest

from stand.detection import coco, show


def jpeg(w: int, h: int) -> bytes:
    return cv2.imencode(".jpg", np.full((h, w, 3), 128, np.uint8))[1].tobytes()


def test_list_is_valid():
    names = coco.read_list()
    assert Counter(name.split("-")[0] for name in names) == dict.fromkeys(
        ("cat", "dog", "car", "person"), 30
    )
    assert len({coco.coco_id(name) for name in names}) == 120
    # 31 characters is the limit for a name on the board: IMAGE_NAME_SIZE in app.h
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
    assert b"\xff\xc0" in data  # an ordinary JPEG: the board cannot read a progressive one


def test_wrong_download_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(coco, "request", lambda url: b"other")
    with pytest.raises(RuntimeError, match="checksum"):
        coco.original("cat-7", hashlib.sha256(b"right").hexdigest(), tmp_path)
    assert not list(tmp_path.iterdir())


def test_download_goes_to_cache(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(coco, "request", lambda url: calls.append(url) or b"right")
    for _ in range(2):
        assert coco.original("cat-7", hashlib.sha256(b"right").hexdigest(), tmp_path) == b"right"
    assert calls == ["https://s3.amazonaws.com/images.cocodataset.org/val2017/000000000007.jpg"]


@pytest.fixture
def board():
    """A TestCard: keeps the pictures in a dictionary and answers like net.cpp."""
    files: dict[str, bytes] = {}
    screen: list[tuple[str, bytes]] = []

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
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.startswith("/api/show"):  # only show, do not save
                screen.append((self.name(), body))
                busy = self.name() == "busy"
                self.reply({"picture": None if busy else self.name(), "sent": len(screen)})
            else:
                files[self.name()] = body
                self.reply({})

        def do_DELETE(self):
            del files[self.name()]
            self.reply({})

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", files, screen
    server.shutdown()


def test_sync_sends_only_what_changed(board):
    url, files, _ = board
    files.update({"cat-1": b"same", "dog-2": b"old", "car-person-3": b"gone", "my-photo": b"mine"})
    pictures = {"cat-1": b"same", "dog-2": b"longer", "person-4": b"new"}
    assert coco.sync(url, pictures) == (2, 1)
    assert files == {**pictures, "my-photo": b"mine"}
    assert coco.sync(url, pictures) == (0, 0)


def test_folder_is_shown_without_saving(board, tmp_path):
    url, files, screen = board
    (tmp_path / "b photo_1.JPG").write_bytes(jpeg(640, 480))
    (tmp_path / "a.png").write_bytes(cv2.imencode(".png", np.zeros((480, 640, 3), np.uint8))[1])
    (tmp_path / "notes.txt").write_text("not a picture")
    assert show.main([str(tmp_path), "--interval", "0", "--testcard", url]) == 0
    assert [name for name, _ in screen] == ["a", "b-photo-1"]
    assert all(b"\xff\xc0" in data for _, data in screen)  # the board gets an ordinary JPEG
    assert not files


def test_show_fails_loudly(board, tmp_path, capsys):
    url, _, screen = board
    with pytest.raises(RuntimeError, match="busy"):
        coco.show(url, "busy", b"jpeg")
    screen.clear()
    (tmp_path / "bad.jpg").write_bytes(b"not a jpeg")
    assert show.main([str(tmp_path), "--testcard", url]) == 1
    assert "bad.jpg: this is not a picture" in capsys.readouterr().err
    assert not screen
