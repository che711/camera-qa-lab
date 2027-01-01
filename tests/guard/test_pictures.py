import json
import re
import shutil
import struct
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import cv2
import numpy as np
import pytest

from stand.detection import coco, sets
from stand.guard import pictures, scene

SOURCE = Path(__file__).parents[2] / "firmware" / "testcard" / "src"
SCENES = [
    ("person", b"room one", b"figure"),
    ("dog", b"second room", b"another figure"),
    ("car", b"r", b"f"),
]


# ---------- the file with the scenes, read by the code of the firmware ----------


@pytest.fixture(scope="module")
def board_reads(tmp_path_factory):
    if not shutil.which("g++"):
        pytest.skip("no g++")
    program = tmp_path_factory.mktemp("pack") / "pack_read"
    code = Path(__file__).with_name("pack_read.cpp")
    subprocess.run(
        [
            *("g++", "-std=c++11", "-O1", "-fsanitize=address,undefined", "-Wall", "-Werror"),
            *(f"-I{SOURCE}", str(code), "-o", str(program)),
        ],
        check=True,
    )

    def read(data: bytes) -> bytes:
        return subprocess.run([program], input=data, capture_output=True, check=True).stdout

    return read


def test_board_reads_what_the_computer_packed(board_reads):
    expected = b"3\n"
    for who, room, figure in SCENES:
        expected += f"{who} {len(room)} {len(figure)}\n".encode() + room + figure
    assert board_reads(pictures.pack(SCENES)) == expected


def spoiled():
    good = pictures.pack(SCENES)
    yield "cut off", good[:-1]
    yield "a byte too many", good + b"x"
    yield "only the head", good[:8]
    yield "empty", b""
    yield "another format", b"PNG1" + good[4:]
    yield "no scenes", good[:4] + struct.pack("<I", 0)
    yield "too many scenes", good[:4] + struct.pack("<I", 2**31) + good[8:]
    yield (
        "huge sizes that wrap around",
        good[:24] + struct.pack("<2I", 2**32 - 1, 2**32 - 1) + good[32:],
    )
    yield "a quote in the name", good.replace(b"dog", b'd"g')
    yield "a name without an end", good.replace(b"car" + bytes(13), b"c" * 16)
    yield "no name", good.replace(b"car", bytes(3))


@pytest.mark.parametrize("data", [pytest.param(data, id=name) for name, data in spoiled()])
def test_board_refuses_a_damaged_file(board_reads, data):
    assert board_reads(data) == b"0\n"


def test_numbers_match_the_firmware():
    code = (SOURCE / "scene.h").read_text(encoding="utf-8")
    numbers = re.search(r"PACK_MAX = (\d+), PACK_NAME = (\d+)", code).groups()
    assert numbers == (str(pictures.MAX_SCENES), str(pictures.NAME_SIZE))


# ---------- the list ----------


def test_list_has_a_person_an_animal_and_a_car_with_known_authors():
    scenes = pictures.read()
    assert [s.who for s in scenes] == ["person", "dog", "car"]
    known = sets.sources()
    empty = {s.id for s in sets.read(sets.EMPTY)}
    for s in scenes:
        assert s.room.id in empty and s.figure.id in known
        assert s.height < coco.VIEW[1]


def test_reserved_name_is_refused(tmp_path):
    path = tmp_path / "scenes.yaml"
    text = pictures.LIST.read_text(encoding="utf-8")
    path.write_text(text.replace("who: dog", "who: dark"), encoding="utf-8")
    with pytest.raises(RuntimeError, match="not dark"):
        pictures.read(path)


def test_figure_gets_smaller_and_keeps_its_shape():
    rnd = np.random.default_rng(1)
    photo = cv2.GaussianBlur(rnd.integers(0, 256, (300, 300, 3), np.uint8), (0, 0), 3)
    png = scene.cut(photo, [np.array([[50, 20], [250, 20], [150, 280]], np.float32)], 200)
    small = pictures.small_figure(png)
    assert len(small) < 0.7 * len(png)
    before, after = (
        cv2.imdecode(np.frombuffer(p, np.uint8), cv2.IMREAD_UNCHANGED).astype(int)
        for p in (png, small)
    )
    inside = before[..., 3] == 255
    assert np.abs(after - before)[inside].max() <= pictures.COLOR_STEP // 2
    assert (after[..., 3][inside] == 255).all()


def test_mirrored_figure_looks_the_other_way():
    photo = np.zeros((100, 100, 3), np.uint8)
    photo[:, :50] = 200  # the left half is light
    png = scene.cut(photo, [np.array([[0, 0], [99, 0], [99, 99], [0, 99]], np.float32)], 50)
    for mirror, light in ((False, 10), (True, 40)):
        figure = pictures.small_figure(png, mirror)
        row = cv2.imdecode(np.frombuffer(figure, np.uint8), cv2.IMREAD_UNCHANGED)[25, :, 0]
        assert row[light] > 150 > 50 > row[50 - light]


# ---------- upload ----------


@pytest.fixture
def board():
    state = {"status": {"guard_scenes": 0}, "got": []}

    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.command == "POST":
                state["got"].append((self.path, body))
                state["status"]["guard_scenes"] = struct.unpack("<I", body[4:8])[0]
            answer = json.dumps(state["status"]).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        do_GET = do_POST = reply

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()


def test_upload(board):
    url, state = board
    data = pictures.pack(SCENES)
    assert pictures.upload(url, data) == 3
    assert state["got"] == [("/api/guard", data)]


def test_old_firmware_is_named(board):
    url, state = board
    state["status"] = {"screen": "menu"}
    with pytest.raises(RuntimeError, match=r"1\.15\.0"):
        pictures.upload(url, b"")
    assert not state["got"]
