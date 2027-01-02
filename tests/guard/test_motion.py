"""motion.c of the camera on drawn rooms. On photos of real ones: stand/guard/motion.py."""

import json
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import cv2
import numpy as np
import pytest

from stand.guard import motion, record, rooms
from stand.guard.motion import DARK, LEARNING, LIGHT, SOURCE, WATCHING

ROOMS = range(6)  # every check is made in different rooms, never in one
W, H = 400, 400
STEP_MS = 500  # between two frames


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    path = tmp_path_factory.mktemp("motion") / "motion_frames"
    options = ["-std=c11", "-O2", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    options += ["-Wall", "-Wextra", "-Werror", f"-I{SOURCE}"]
    files = [str(Path(__file__).with_name("motion_frames.c")), str(SOURCE / "motion.c")]
    subprocess.run(["gcc", *options, *files, "-o", str(path), "-lm"], check=True)
    return path


@dataclass
class Said:
    state: int
    cells: int
    box: tuple[int, int, int, int]
    light: float
    left_half: int


def run(program, frames, step_ms=STEP_MS, slow=0) -> list[Said]:
    """``slow``: so many first frames come every STEP_MS, the others every step_ms."""
    parts, ms = [struct.pack("i", len(frames))], 1000
    for n, frame in enumerate(frames):
        ms += STEP_MS if n < slow else step_ms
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


@cache
def grain() -> np.ndarray:
    """Noise for all the frames. Each one takes another place of it: faster than new noise."""
    return np.random.default_rng(1).standard_normal((H + 200, W + 200, 3), np.float32)


def seen(picture: np.ndarray, count: int, seed: int = 0, noise: float = 4) -> list[np.ndarray]:
    """The same picture as the camera gives it: every time with other noise."""
    rnd = np.random.default_rng(seed)
    h, w = picture.shape[:2]
    places = rnd.integers(0, 200, (count, 2))
    return [picture + noise * grain()[y : y + h, x : x + w] for y, x in places]


def motions(said: list[Said]) -> list[bool]:
    return [s.cells > 0 for s in said]


def test_knows_nothing_about_the_hardware():
    """The firmware builds it too, but no header of it may get in."""
    for name in ("motion.c", "motion.h"):
        used = re.findall(r'#include [<"](.+?)[>"]', (SOURCE / name).read_text(encoding="utf-8"))
        assert set(used) <= {"motion.h", "stdbool.h", "stdint.h", "string.h", "math.h"}


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("noise", [0, 4, 15])
def test_empty_room(program, seed, noise):
    said = run(program, seen(room(seed), 30, seed, noise))
    assert not any(motions(said))
    assert said[0].state == LEARNING
    assert {s.state for s in said[8:]} == {WATCHING}


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("noise", [4, 15])
def test_somebody_comes_in(program, seed, noise):
    empty, figure = room(seed), somebody(seed)
    places = range(-40, W, 30)
    frames = seen(empty, 10, seed, noise)
    for n, x in enumerate(places):
        frames += seen(put(empty, figure, x), 1, n, noise)
    said = run(program, frames)[10:]
    assert all(motions(said))
    for x, s in zip(places, said, strict=True):
        left, top, right, bottom = s.box
        assert x - 40 <= left < right <= x + 70 + 40  # a cell around, and the window of a cell
        assert 150 - 30 <= top < bottom <= 150 + 180 + 30


@pytest.mark.parametrize("seed", ROOMS)
def test_at_the_rate_of_the_video(program, seed):
    """33 ms between frames instead of 500: the figure makes 2 pixels in this time."""
    empty, figure = room(seed), somebody(seed)
    frames = seen(empty, 30, seed)
    for n, x in enumerate(range(0, 100, 2)):
        frames += seen(put(empty, figure, x), 1, n)
    said = run(program, frames, 33, slow=10)
    assert not any(motions(said[:30]))
    assert all(motions(said[31:]))


@pytest.mark.parametrize("seed", ROOMS)
def test_stands_still_after_coming(program, seed):
    """It was motion while he walked. Then it is over, and when he leaves, it is motion again."""
    empty, figure = room(seed), somebody(seed)
    there = put(empty, figure, 150)
    frames = seen(empty, 10, seed) + seen(there, 40, seed) + seen(put(empty, figure, 190), 1)
    moves = motions(run(program, frames))
    assert moves[10] and not any(moves[13:50]) and moves[50]


@pytest.mark.parametrize("seed", ROOMS)
def test_moved_thing_becomes_a_part_of_the_room(program, seed):
    empty, chair = room(seed), somebody(seed, 90, 90)
    there = put(empty, chair, 100)
    # After half a minute nothing is left of the change, so somebody in front of the chair is seen
    # against the chair and not against what was behind it.
    frames = seen(empty, 10, seed) + seen(there, 60, seed) + seen(empty, 1)
    moves = motions(run(program, frames))
    assert moves[10] and not any(moves[13:70]) and moves[70]


@pytest.mark.parametrize("seed", ROOMS)
def test_who_stood_there_from_the_start(program, seed):
    """Nobody moves until he leaves, and then the empty place does not stay motion for long."""
    empty = room(seed)
    there = put(empty, somebody(seed), 150)
    moves = motions(run(program, seen(there, 20, seed) + seen(empty, 20, seed)))
    assert not any(moves[:20]) and moves[20] and not any(moves[23:])


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("factor", [0.35, 0.6, 1.4])
def test_light_of_the_whole_room(program, seed, factor):
    empty, figure = room(seed), somebody(seed)
    other = empty * factor
    frames = seen(empty, 10, seed) + seen(other, 10, seed)
    # He leaves in the same moment as the light changes back: that frame may be motion or not.
    frames += seen(put(other, figure * factor, 150), 1) + seen(empty, 5, seed)
    said = run(program, frames)
    moves = motions(said)
    assert LIGHT in {said[10].state, said[11].state}
    assert {s.state for s in said[13:20]} == {WATCHING}
    assert not any(moves[:20]) and moves[20] and not any(moves[22:])


@pytest.mark.parametrize("seed", ROOMS)
def test_lamp_in_one_side(program, seed):
    empty = room(seed)
    strength = 0.4 * np.exp(-((np.arange(W, dtype=np.float32) / (0.6 * W)) ** 2))[None, :, None]
    lit = empty * (1 - strength) + 230 * strength
    frames = seen(empty, 10, seed) + seen(lit, 6, seed) + seen(empty, 6, seed)
    assert not any(motions(run(program, frames)))


def curve(picture: np.ndarray, power: float) -> np.ndarray:
    """Dark places become brighter much more than bright ones, as the camera does it."""
    return 255 * (picture.clip(0, 255) / 255) ** power


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("power", [0.6, 1.6])
def test_light_that_does_not_reach_everything(program, seed, power):
    """A black frame around the room stays as it was: along it thin lines of the pattern change."""
    empty = room(seed)
    other = curve(empty, power)
    for picture in (empty, other):
        cv2.rectangle(picture, (0, 0), (W - 1, H - 1), (12, 12, 12), 50)
    frames = seen(empty, 10, seed) + seen(other, 6, seed) + seen(empty, 6, seed)
    said = run(program, frames)
    assert LIGHT in {s.state for s in said} and not any(motions(said))


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("power", [0.45, 2.2])
def test_light_in_a_room_full_of_small_things(program, seed, power):
    """Books on a shelf: dark and bright ones change differently, so much is left, but not most."""
    shelf = np.random.default_rng(seed).integers(20, 235, (H // 16, W // 16, 1)).astype(np.float32)
    empty = room(seed)
    empty[:, W // 2 :] = cv2.resize(shelf, (W, H), interpolation=cv2.INTER_NEAREST)[
        :, W // 2 :, None
    ]
    frames = seen(empty, 10, seed) + seen(curve(empty, power), 6, seed) + seen(empty, 6, seed)
    said = run(program, frames)
    assert LIGHT in {s.state for s in said} and not any(motions(said))


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("power", [0.6, 1.6])
def test_somebody_comes_in_and_the_exposure_changes(program, seed, power):
    """He is dark or bright, so automatic exposure changes the whole frame in the same moment."""
    empty, figure = room(seed), somebody(seed)
    frames = seen(empty, 10, seed)
    for n, x in enumerate((100, 130, 160)):
        frames += seen(curve(put(empty, figure, x), power), 1, n)
    said = run(program, frames)
    assert said[10].state == LIGHT and not any(motions(said[:10])) and all(motions(said[10:]))


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("power", [0.8, 1.3])
def test_white_thing_is_put_and_the_exposure_changes(program, seed, power):
    """Too bright to compare, and it does not move after that: this frame is the only chance."""
    empty = room(seed) * 0.8
    there = curve(empty, power)
    cv2.circle(there, (200, 250), 70, (255, 255, 255), -1)
    moves = motions(run(program, seen(empty, 10, seed) + seen(there, 6, seed)))
    assert not any(moves[:10]) and moves[10] and not any(moves[13:])


@pytest.mark.parametrize("seed", ROOMS)
def test_bright_wall_becomes_white(program, seed):
    """The sensor shows 252 for everything that is brighter: the wall is not new."""
    empty = room(seed)
    empty[:150] = np.linspace(238, 244, W)[None, :, None]
    white = empty.copy()
    white[:150] = 255
    assert not any(motions(run(program, seen(empty, 10, seed, 2) + seen(white, 6, seed, 2))))


def pushed(picture: np.ndarray, x: float, y: float) -> np.ndarray:
    place = np.float32([[1, 0, x], [0, 1, y]])
    return cv2.warpAffine(picture, place, (W, H), borderMode=cv2.BORDER_REPLICATE)


@pytest.mark.parametrize("seed", ROOMS)
@pytest.mark.parametrize("push", [(0.5, 0.3), (-1, 0.5), (1.5, -1.5)])
def test_camera_is_pushed(program, seed, push):
    """A door slams, and every edge in the room moves. Somebody who comes in then is seen."""
    empty, figure = room(seed), somebody(seed)
    there = pushed(put(empty, figure, 150), *push)
    frames = seen(empty, 10, seed) + seen(pushed(empty, *push), 2, seed) + seen(empty, 2, seed)
    said = run(program, [*frames, *seen(there, 1)])
    assert not any(motions(said[:-1])) and said[-1].cells
    left, top, right, bottom = said[-1].box
    assert 150 - 40 <= left < right <= 150 + 70 + 40
    assert 150 - 30 <= top < bottom <= 150 + 180 + 30


@pytest.mark.parametrize("seed", ROOMS)
def test_knock_during_a_frame(program, seed):
    """Somebody knocks on the table: some frames are smeared as a whole, then it is over."""
    empty, figure = room(seed), somebody(seed)
    trace = np.eye(13, dtype=np.float32) / 13
    frames = seen(empty, 15, seed)
    for share in (1, 0.8, 0.4, 0.2):
        frames += seen(share * cv2.filter2D(empty, -1, trace) + (1 - share) * empty, 1, seed)
    frames += seen(empty, 20, seed) + seen(put(empty, figure, 150), 1)
    moves = motions(run(program, frames, 33, slow=10))
    assert not any(moves[:-1]) and moves[-1]


@pytest.mark.parametrize("seed", ROOMS)
def test_not_sharp_for_long(program, seed):
    """A knock does not last for a second: something is in front of the lens."""
    empty = room(seed)
    frames = seen(empty, 15, seed) + seen(cv2.GaussianBlur(empty, (0, 0), 12), 20, seed)
    moves = motions(run(program, frames, 100, slow=10))
    assert not any(moves[:15]) and any(moves[16:])


@pytest.mark.parametrize("seed", ROOMS)
def test_darkness(program, seed):
    empty, figure = room(seed), somebody(seed)
    black = np.zeros_like(empty)
    frames = seen(empty, 10, seed) + seen(black, 5, seed, 2) + seen(empty, 3, seed)
    said = run(program, frames + seen(put(empty, figure, 150), 1))
    assert {s.state for s in said[10:15]} == {DARK}
    assert not any(motions(said[:-1])) and said[-1].cells
    assert said[15].state == WATCHING  # the room was measured before it got dark


@pytest.mark.parametrize("seed", ROOMS)
def test_two_limits_of_darkness(program, seed):
    """Between them the answer stays as it was: in the twilight it must not change all the time."""
    code = (SOURCE / "motion.c").read_text(encoding="utf-8")
    into, out = (
        float(re.search(rf"#define {n}\s+([\d.]+)f", code)[1]) for n in ("DARK_IN", "DARK_OUT")
    )
    assert into < out
    empty = room(seed) / np.percentile(room(seed)[..., 1], 90)
    between = empty * ((into + out) / 2 + 2)  # RGB565 cuts 2 levels off on average
    said = run(program, seen(between, 12, seed, 0) + seen(empty * 0, 2) + seen(between, 3, seed, 0))
    assert into < said[0].light < out
    assert DARK not in {s.state for s in said[:12]}
    assert {s.state for s in said[12:]} == {DARK}


@pytest.mark.parametrize("seed", ROOMS)
def test_curtain_that_always_sways(program, seed):
    """It swayed while the room was measured, so it is not motion. Somebody in another place is."""
    empty, curtain = room(seed), somebody(seed, 60, 200)
    sway = [put(empty, curtain, 20 + 4 * (n % 3), 20) for n in range(40)]
    frames = [seen(p, 1, n)[0] for n, p in enumerate(sway)]
    frames += seen(put(sway[0], somebody(seed + 50), 280), 1)
    said = run(program, frames)
    assert not any(motions(said[:-1])) and said[-1].cells
    assert said[-1].left_half == 0


@pytest.mark.parametrize("seed", ROOMS)
def test_somebody_walks_out_while_the_room_is_measured(program, seed):
    """The owner turns the guard on and leaves. Later a stranger walks where he did."""
    empty = room(seed)
    frames = [seen(put(empty, somebody(seed), x), 1, x)[0] for x in range(150, 400, 50)]
    frames += seen(empty, 60, seed)
    frames += [seen(put(empty, somebody(seed + 50), x), 1, x)[0] for x in range(0, 300, 60)]
    moves = motions(run(program, frames))
    assert not any(moves[10:65]) and sum(moves[65:]) >= 4


@pytest.mark.parametrize("size", [(800, 800), (800, 640), (1280, 960), (1920, 1080), (800, 1280)])
def test_every_size_of_the_camera(program, size):
    w, h = size
    for seed in (1, 2):
        empty, figure = room(seed, w, h), somebody(seed, w // 6, h // 3)
        x, y = w * 3 // 5, h // 3
        said = run(program, [empty] * 8 + [put(empty, figure, x, y)])
        left, top, right, bottom = said[-1].box
        edge = max(w, h) / 20 + 1  # two cells
        assert said[7].state == WATCHING and not any(motions(said[:8]))
        assert abs(left - x) < edge and abs(right - x - w // 6) < edge
        assert abs(top - y) < edge and abs(bottom - y - h // 3) < edge
        assert said[-1].left_half == 0


def test_another_size_on_the_way(program):
    """Somebody has changed the mode of the camera: the room is measured anew."""
    small, big = room(1, 400, 400), room(1, 640, 480)
    said = run(program, [small] * 8 + [big] * 8)
    assert said[7].state == WATCHING and said[8].state == LEARNING and said[15].state == WATCHING
    assert not any(motions(said))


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
