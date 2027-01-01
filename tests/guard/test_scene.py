import json
import re
import shutil
import struct
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np
import pytest

from stand.detection import coco
from stand.guard import scene

SOURCE = Path(__file__).parents[2] / "firmware" / "testcard" / "src"
W, H = coco.VIEW


# ---------- the arithmetic of the firmware ----------


@pytest.fixture(scope="module")
def firmware(tmp_path_factory):
    if not shutil.which("g++"):
        pytest.skip("no g++")
    program = tmp_path_factory.mktemp("scene") / "scene_rows"
    code = Path(__file__).with_name("scene_rows.cpp")
    subprocess.run(
        [
            *("g++", "-std=c++11", "-O1", "-fsanitize=address,undefined", "-Wall", "-Werror"),
            *(f"-I{SOURCE}", str(code), "-o", str(program)),
        ],
        check=True,
    )
    return program


def turned(picture: np.ndarray) -> np.ndarray:
    """As it lies in the memory of the board: the first row is the right edge of the picture."""
    return np.ascontiguousarray(np.rot90(picture))


def expected(room: np.ndarray, figure: np.ndarray, x: int, y: int) -> np.ndarray:
    """The figure over the background, worked out in a simple way: point by point."""
    h, w = figure.shape[:2]
    wide = np.zeros((H + 2 * h, W + 2 * w, 3), np.int64)
    wide[h : h + H, w : w + W] = room
    if -w < x < W and -h < y < H:
        place = wide[y + h : y + 2 * h, x + w : x + 2 * w]
        a = figure[..., :1].astype(np.int64)
        place[:] = (figure[..., 1:] * a + place * (255 - a) + 127) // 255
    return wide[h : h + H, w : w + W].astype(np.uint8)


def test_moving_figure_leaves_no_trace(firmware):
    rnd = np.random.default_rng(1)
    room = rnd.integers(0, 256, (H, W, 3), np.uint8)
    figure = rnd.integers(0, 256, (90, 60, 4), np.uint8)
    figure[:30, :, 0], figure[60:, :, 0] = 0, 255  # transparent above, opaque below
    places = [(-60, 100), (-30, 110), (0, 120), (7, 120), (290, 300), (320, 300), (100, -50)]
    places += [(int(x), int(y)) for x, y in rnd.integers(-100, 380, (25, 2))]
    data = turned(room).tobytes() + struct.pack("2i", 60, 90) + turned(figure).tobytes()
    data += struct.pack(f"{1 + 2 * len(places)}i", len(places), *np.ravel(places))
    out = subprocess.run([firmware], input=data, capture_output=True, check=True).stdout

    size = 3 * W * H + 4
    assert len(out) == size * len(places)
    points = []
    for n, (x, y) in enumerate(places):
        one = out[n * size : (n + 1) * size]
        got = np.frombuffer(one[:-4], np.uint8).reshape(W, H, 3)
        np.testing.assert_array_equal(got, turned(expected(room, figure, x, y)), f"at {x}, {y}")
        points.append(struct.unpack("i", one[-4:])[0])
    assert points[0] == 0  # still behind the edge
    assert points[3] == (60 + 7) * 90  # a small step redraws the figure and its trace, no more


def test_sizes_match_firmware():
    code = (SOURCE / "scene.h").read_text(encoding="utf-8")
    assert re.search(r"SCENE_W = (\d+), SCENE_H = (\d+)", code).groups() == (str(W), str(H))


# ---------- figures ----------


def test_cut_figure_keeps_its_colors_to_the_edge():
    photo = np.full((400, 400, 3), (0, 255, 0), np.uint8)
    photo[100:300, 150:250] = (0, 0, 255)
    corners = np.array([[150, 100], [249, 100], [249, 299], [150, 299]], np.float32)
    png = scene.cut(photo, [corners], 50)
    assert scene.size_of(png) == (25, 50)
    figure = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED)
    solid = figure[figure[..., 3] > 0]
    assert (solid[:, 2] >= 250).all() and (solid[:, 1] <= 5).all()  # no green around the red


def test_wide_figure_fits_the_screen():
    photo = np.zeros((100, 1000, 3), np.uint8)
    corners = np.array([[0, 0], [999, 0], [999, 99], [0, 99]], np.float32)
    assert scene.size_of(scene.cut(photo, [corners], 300)) == (W, 32)


@pytest.mark.parametrize("size", [(640, 480), (480, 640), (320, 368)])
def test_room_covers_the_whole_view(size):
    w, h = size
    jpeg = cv2.imencode(".jpg", np.full((h, w, 3), 200, np.uint8))[1].tobytes()
    room = cv2.imdecode(np.frombuffer(scene.fill(jpeg), np.uint8), cv2.IMREAD_COLOR)
    assert room.shape == (H, W, 3)
    assert room.min() > 190


# ---------- commands ----------


class Board:
    """The scene of the TestCard: answers like net.cpp, every move is over at the next question."""

    def __init__(self):
        self.calls: list[str] = []
        self.scene = None
        self.accept = 1  # how many times a request to move is carried out

    def move(self, q):
        number = (self.scene["move"] if self.scene else 0) + self.accept
        if number:
            times = {"entered_us": 1_000_000, "left_us": 4_500_000, "draw_us": 30_000}
            self.scene = {"move": number, "moving": True, **times}
        return {"scene": self.scene}

    def answer(self, method, url):
        path, q = url.path.removeprefix("/api/"), parse_qs(url.query)
        if method == "POST":
            self.calls.append(f"{path}?{url.query}" if url.query else path)
        if path == "move":
            return self.move(q)
        if path == "show":
            self.scene = None
            return {"sent": 1, "picture": q["name"][0]}
        if path == "signal":
            return {"signal": {"on": q["ms"] != ["0"]}}
        answer = {"scene": self.scene and dict(self.scene)}
        if path == "live" and self.scene:
            self.scene["moving"] = False
        return answer


@pytest.fixture
def board():
    state = Board()

    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps(state.answer(self.command, urlparse(self.path))).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = reply

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()


def test_walk_with_a_stop(board):
    url, state = board
    scene.send(url, b"jpeg", b"png")
    assert scene.walk(url, (100, 250), 4, 0.01)["left_us"] == 4_500_000
    assert state.calls == [
        "show?name=room",
        "figure",
        "move?x=110&y=108&ms=2000&from_x=-100&from_y=108",
        "move?x=320&y=108&ms=2000",  # goes on from where it stands
    ]


@pytest.mark.parametrize("times", [0, 2])
def test_move_must_start_once(board, times):
    url, state = board
    state.accept = times
    with pytest.raises(RuntimeError, match=f"started {times} times"):
        scene.move(url, (0, 0), 1, (-10, 0))


def test_signal(board, capsys):
    url, state = board
    assert scene.main(["--signal", "2.5", "--testcard", url]) == 0
    assert state.calls == ["signal?ms=2500"]
