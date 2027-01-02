"""The stand around motion.c of the camera: stand/guard/motion.py and the list of rooms.

motion.c itself is tested in its own repository, firmware/p4-camera/tests."""

import json
import shutil
import struct
import subprocess
from dataclasses import dataclass

import cv2
import numpy as np
import pytest

from stand.guard import motion, record, rooms
from stand.guard.motion import SOURCE

W, H = 400, 400
STEP_MS = 500  # between two frames


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    path = tmp_path_factory.mktemp("motion") / "motion_frames"
    options = ["-std=c11", "-O2", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    options += ["-Wall", "-Wextra", "-Werror", f"-I{SOURCE}"]
    files = [str(SOURCE.parent / "tests" / "motion_frames.c"), str(SOURCE / "motion.c")]
    subprocess.run(["gcc", *options, *files, "-o", str(path), "-lm"], check=True)
    return path


@dataclass
class Said:
    state: int
    cells: int
    box: tuple[int, int, int, int]
    light: float
    left_half: int


def run(program, frames) -> list[Said]:
    parts, ms = [struct.pack("i", len(frames))], 1000
    for frame in frames:
        ms += STEP_MS
        h, w = frame.shape[:2]
        pixels = motion.rgb565(frame.clip(0, 255).round().astype(np.uint8))
        parts += [struct.pack("3i", w, h, ms), pixels.tobytes()]
    data = b"".join(parts)
    out = subprocess.run([program], input=data, capture_output=True, check=True).stdout.decode()
    said = [line.split() for line in out.splitlines()]
    return [
        Said(int(s[0]), int(s[1]), tuple(map(int, s[2:6])), float(s[6]), int(s[7])) for s in said
    ]


def room(seed: int, w: int = W, h: int = H) -> np.ndarray:
    """Walls, furniture and some small things: rectangles of random colors, a bit blurred."""
    rnd = np.random.default_rng(seed)
    picture = np.full((h, w, 3), rnd.integers(60, 200, 3), np.float32)
    for size in (0.6, 0.6, 0.3, 0.3, 0.3, 0.15, 0.15, 0.15, 0.15, 0.08, 0.08, 0.08):
        x, y = int(rnd.integers(0, w)), int(rnd.integers(0, h))
        corner = x + int(size * w), y + int(size * h)
        cv2.rectangle(picture, (x, y), corner, rnd.integers(20, 235, 3).tolist(), -1)
    return cv2.GaussianBlur(picture, (0, 0), 1.5)


def somebody(seed: int, w: int = 70, h: int = 180) -> np.ndarray:
    return room(1000 + seed, w, h)


def put(picture: np.ndarray, figure: np.ndarray, x: int, y: int = 150) -> np.ndarray:
    h, w = figure.shape[:2]
    out = picture.copy()
    left, right = max(x, 0), min(x + w, picture.shape[1])
    if left < right:
        out[y : y + h, left:right] = figure[:, left - x : right - x]
    return out


# ---------- the program that plays the recordings ----------


def test_the_same_answers_from_python(program):
    empty, figure = room(3), somebody(3)
    frames = [empty] * 8 + [put(empty, figure, x) for x in range(0, 200, 40)]
    code = motion.Motion()
    for n, (frame, said) in enumerate(zip(frames, run(program, frames), strict=True)):
        picture = motion.rgb565(frame.clip(0, 255).round().astype(np.uint8))
        assert code.frame(picture, (1000 + n * STEP_MS) * 1000) == (said.cells > 0)
        head = code.head
        assert (head.state, head.cells) == (said.state, said.cells)
        assert (head.left, head.top, head.right, head.bottom) == said.box
        assert code.map.sum() == said.cells
        assert code.inside((0, 0, W // 2, H)) == said.left_half


def test_limits_can_be_changed_for_a_trial():
    empty, figure = (
        motion.rgb565(p.astype(np.uint8)) for p in (room(1), put(room(1), somebody(1), 9))
    )
    for limits, expected in (((), True), ((("LEAST", "1000.0f"),), False)):
        code = motion.Motion(limits)
        for n in range(8):
            code.frame(empty, n * 500_000)
        assert code.frame(figure, 8 * 500_000) is expected
    with pytest.raises(RuntimeError, match="no NOTHING"):
        motion.Motion((("NOTHING", "1"),))


def test_alarm_needs_motion_inside_a_box():
    empty, figure = room(1), somebody(1)
    code = motion.Motion()
    for n, picture in enumerate([*[empty] * 8, put(empty, figure, 200)]):
        code.frame(motion.rgb565(picture.astype(np.uint8)), n * 500_000)
    here, aside = [195, 150, 275, 330], [20, 150, 100, 330]

    def rings(name, score, box):
        return motion.alarm(code, [{"class": name, "score": score, "box": box}])

    assert rings("person", 0.8, here) and rings("bus", 0.8, here) and rings("cat", 0.8, here)
    assert not rings("person", 0.8, aside)  # a jacket on a hook, and the curtain next to it moves
    assert not rings("chair", 0.8, here)
    assert not rings("person", 0.3, here)


# ---------- the list of rooms ----------


def test_groups_share_nothing():
    visits = rooms.read()
    groups = {g: [v for v in visits if v.group == g] for g in rooms.GROUPS}
    assert [len(groups[g]) for g in rooms.GROUPS] == [60, 100, 45]
    assert len({v.room for v in visits}) == len(visits) == len(rooms.chosen())
    photos = {
        g: {f.photo for v in vs for f in (v.comes, v.stands, v.thing)} for g, vs in groups.items()
    }
    assert not photos["tune"] & photos["check"]
    assert not photos["spare"] & (photos["tune"] | photos["check"])
    for group in ("tune", "check"):
        automatic = sum(v.exposure == rooms.AUTO for v in groups[group])
        assert automatic == len(groups[group]) / 2
        assert {v.comes.who for v in groups[group]} == set(rooms.WHO)


@pytest.mark.parametrize("group, count", [("tune", 6), ("check", 20), ("spare", 9)])
def test_visits_in_real_time_are_of_every_kind(group, count):
    chosen = record.some([v for v in rooms.read() if v.group == group], count)
    assert len({v.room for v in chosen}) == count
    assert {v.comes.who for v in chosen} == set(rooms.WHO)
    assert {v.exposure for v in chosen} == {rooms.FIXED, rooms.AUTO}


def test_licenses_of_the_photos_are_known():
    from stand.detection import sets

    known = sets.sources()
    for v in rooms.read():
        assert {v.room, v.comes.photo, v.stands.photo, v.thing.photo} <= set(known)


def test_list_is_written_once(tmp_path):
    with pytest.raises(RuntimeError, match="already there"):
        rooms.build()
    assert json.loads(rooms.VISITS.read_text().splitlines()[0])["room"] in rooms.chosen()
