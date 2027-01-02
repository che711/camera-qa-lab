"""alarm.c of the camera together with motion.c, on drawn rooms, in every mode of the camera."""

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

SOURCE = Path(__file__).resolve().parents[2] / "firmware" / "p4-camera" / "main"
MODES = [(800, 640), (800, 800), (800, 1280), (1280, 960), (1920, 1080)]
LEARNING, WATCHING, LIGHT, DARK = range(4)  # motion_state_t
PERSON, VEHICLE, ANIMAL = 1, 2, 4
ALL = PERSON | VEHICLE | ANIMAL
ON, OFF = 1, 2  # the button of the siren
STEP_MS = 500  # about as often as the model can look
QUIET_S = 30

Box = tuple[str, float, tuple[int, int, int, int]]


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    path = tmp_path_factory.mktemp("alarm") / "alarm_frames"
    options = ["-std=c11", "-O2", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    options += ["-Wall", "-Wextra", "-Werror", f"-I{SOURCE}"]
    files = [str(Path(__file__).with_name("alarm_frames.c"))]
    files += [str(SOURCE / name) for name in ("motion.c", "alarm.c")]
    subprocess.run(["gcc", *options, *files, "-o", str(path), "-lm"], check=True)
    return path


@dataclass
class Step:
    frame: np.ndarray | None = None  # None: only the time goes
    boxes: tuple[Box, ...] = ()
    after_ms: int = STEP_MS
    button: int = 0


@dataclass
class Said:
    state: int
    cells: int
    who: int
    on: bool
    over: bool
    siren: bool
    mark: str


def run(program, steps: list[Step], loud: int = ALL) -> list[Said]:
    parts, ms = [struct.pack("i", len(steps))], 1000
    for step in steps:
        ms += step.after_ms
        h, w = step.frame.shape[:2] if step.frame is not None else (0, 0)
        parts.append(struct.pack("6i", w, h, ms, len(step.boxes), loud, step.button))
        for name, score, box in step.boxes:
            parts.append(struct.pack("16sf4i", name.encode(), score, *box))
        if step.frame is not None:
            parts.append(rgb565(step.frame).tobytes())
    done = subprocess.run([program], input=b"".join(parts), capture_output=True, check=True)
    lines = [line.split() for line in done.stdout.decode().splitlines()]
    assert len(lines) == len(steps)
    return [Said(*map(int, s[:3]), *(x == "1" for x in s[3:6]), s[6]) for s in lines]


def rgb565(bgr: np.ndarray) -> np.ndarray:
    b, g, r = (bgr[..., n].clip(0, 255).round().astype(np.uint16) for n in range(3))
    return (r >> 3) << 11 | (g >> 2) << 5 | b >> 3


@cache
def drawn(seed: int, w: int, h: int) -> np.ndarray:
    """Rectangles of random colors, a bit blurred: a room, or somebody who stands in it."""
    rnd = np.random.default_rng(seed)
    picture = np.full((h, w, 3), rnd.integers(60, 200, 3), np.float32)
    for size in (0.6, 0.6, 0.3, 0.3, 0.3, 0.15, 0.15, 0.15, 0.15, 0.08, 0.08, 0.08):
        x, y = int(rnd.integers(0, w)), int(rnd.integers(0, h))
        corner = x + int(size * w), y + int(size * h)
        cv2.rectangle(picture, (x, y), corner, rnd.integers(20, 235, 3).tolist(), -1)
    return cv2.GaussianBlur(picture, (0, 0), 1.5)


@cache
def grain(w: int, h: int) -> np.ndarray:
    return np.random.default_rng(1).standard_normal((h + 64, w + 64, 3), np.float32)


class Room:
    """A room in one mode of the camera. Places and sizes are parts of the frame."""

    def __init__(self, mode: tuple[int, int], seed: int = 1) -> None:
        self.w, self.h = mode
        self.empty = drawn(seed, self.w, self.h)
        self.taken = 0

    def box(self, x: float, y: float, w: float, h: float) -> tuple[int, int, int, int]:
        left, top = round(x * self.w), round(y * self.h)
        return left, top, left + round(w * self.w), top + round(h * self.h)

    def frame(self, *things: tuple[int, tuple[int, int, int, int]]) -> np.ndarray:
        """Things, a seed and a box each, in front of the room. Every frame has its own noise."""
        out = self.empty.copy()
        for seed, (left, top, right, bottom) in things:
            thing = drawn(1000 + seed, right - left, bottom - top)
            x0, x1 = max(left, 0), min(right, self.w)
            out[top:bottom, x0:x1] = thing[:, x0 - left : x1 - left]
        self.taken += 1
        y, x = np.random.default_rng(self.taken).integers(0, 64, 2)
        return out + 3 * grain(self.w, self.h)[y : y + self.h, x : x + self.w]

    def quiet(self, count: int = 8, *things, boxes: tuple[Box, ...] = ()) -> list[Step]:
        return [Step(self.frame(*things), boxes) for _ in range(count)]


PLACES = [0.1, 0.2, 0.3, 0.4]  # where who comes in stands, frame by frame


def walk(room: Room, name: str, size=(0.2, 0.5), y=0.3, seed=1, places=PLACES, score=0.8):
    steps = []
    for x in places:
        box = room.box(x, y, *size)
        steps.append(Step(room.frame((seed, box)), ((name, score, box),)))
    return steps


# ---------- in every mode ----------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "name, kind, mark",
    [("person", PERSON, "person"), ("truck", VEHICLE, "vehicle"), ("dog", ANIMAL, "animal")],
)
def test_somebody_comes_in(program, mode, name, kind, mark):
    room = Room(mode)
    said = run(program, [*room.quiet(), *walk(room, name)])
    assert said[7].state == WATCHING and not any(s.on or s.cells for s in said[:8])
    assert [s.who for s in said[8:]] == [kind] * 4
    assert all(s.on and s.siren and s.mark == mark for s in said[8:])


@pytest.mark.parametrize("mode", MODES)
def test_motion_and_a_person_in_different_places(program, mode):
    """A jacket that the model takes for a person, and a curtain that sways on the other side."""
    room = Room(mode)
    jacket = ("person", 0.9, room.box(0.7, 0.3, 0.2, 0.5))
    steps = room.quiet(boxes=(jacket,))
    for x in (0.05, 0.1, 0.05, 0.1):
        steps.append(Step(room.frame((2, room.box(x, 0.2, 0.15, 0.5))), (jacket,)))
    said = run(program, steps)
    assert all(s.cells for s in said[8:]) and not any(s.on or s.siren for s in said)


@pytest.mark.parametrize("mode", MODES)
def test_something_else_moves(program, mode):
    room = Room(mode)
    said = run(program, [*room.quiet(), *walk(room, "chair"), *walk(room, "person", score=0.49)])
    assert all(s.cells for s in said[8:12]) and not any(s.on for s in said)


@pytest.mark.parametrize("mode", MODES)
def test_over_after_half_a_minute_of_quiet(program, mode):
    room = Room(mode)
    last = room.box(PLACES[-1], 0.3, 0.2, 0.5)
    stays = (("person", 0.8, last),)  # stands still, and the model still sees somebody
    steps = [*room.quiet(), *walk(room, "person")]
    steps += room.quiet(2 * (QUIET_S + 4), (1, last), boxes=stays)
    said = run(program, steps)
    ends = [n for n, s in enumerate(said) if s.over]
    moved = max(n for n, s in enumerate(said) if s.who)
    assert ends == [moved + 2 * QUIET_S]
    assert all(s.on for s in said[8 : ends[0]]) and not any(s.on for s in said[ends[0] :])
    assert said[-1].mark == "person"  # the file of the event gets its name after the end


@pytest.mark.parametrize("before, after", list(zip(MODES, MODES[1:] + MODES[:1], strict=True)))
def test_another_mode_on_the_way(program, before, after):
    """The room is learnt anew, and then the guard goes on."""
    old, new = Room(before), Room(after)
    said = run(program, [*old.quiet(), *walk(old, "person"), *new.quiet(), *walk(new, "person")])
    learnt = said[12:20]
    assert [s.state for s in learnt[:5]] == [LEARNING] * 5 and learnt[-1].state == WATCHING
    assert not any(s.cells for s in learnt) and all(s.on for s in learnt)  # not half a minute yet
    assert [s.who for s in said[20:]] == [PERSON] * 4


@pytest.mark.parametrize("mode", MODES)
def test_dark(program, mode):
    room = Room(mode)
    night = Step(np.full((room.h, room.w, 3), 3, np.float32), (("person", 0.9, (0, 0, *mode)),))
    said = run(program, [*room.quiet(), night, night, *room.quiet(3), *walk(room, "cat")])
    assert [s.state for s in said[8:10]] == [DARK] * 2
    assert not any(s.on for s in said[:13]) and said[-1].on


# ---------- who the event is about ----------


def test_person_and_dog(program):
    room, steps = Room((800, 800)), []
    for x in PLACES:
        person, dog = room.box(x, 0.2, 0.2, 0.6), room.box(x + 0.25, 0.6, 0.2, 0.2)
        steps.append(
            Step(room.frame((1, person), (2, dog)), (("person", 0.8, person), ("dog", 0.7, dog)))
        )
    said = run(program, [*room.quiet(), *steps])
    assert said[-1].who == PERSON | ANIMAL and said[-1].mark == "person-animal"


def sleeping_dog(room: Room, places: list[float]) -> list[Step]:
    dog = room.box(0.5, 0.7, 0.2, 0.15)
    steps = room.quiet(8, (2, dog), boxes=(("dog", 0.9, dog),))
    for x in places:
        person = room.box(x, 0.2, 0.2, 0.7)
        frame = room.frame((2, dog), (1, person))
        steps.append(Step(frame, (("dog", 0.9, dog), ("person", 0.8, person))))
    return steps


@pytest.mark.parametrize("mode", MODES)
def test_sleeping_dog(program, mode):
    """It is in the frame, and it does not move: the event is about the person."""
    said = run(program, sleeping_dog(Room(mode), [0.0, 0.08, 0.16, 0.24]))
    assert not any(s.on for s in said[:8])
    assert said[-1].mark == "person"


@pytest.mark.parametrize("mode", MODES)
def test_person_walks_in_front_of_a_sleeping_dog(program, mode):
    """Something moves in the box of the dog, but it is the person, or where he just was."""
    for places in ([0.2, 0.3, 0.4, 0.45, 0.5, 0.6, 0.7, 0.8], [0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2]):
        said = run(program, sleeping_dog(Room(mode), places))
        assert all(s.who == PERSON for s in said[8:]) and said[-1].mark == "person"


@pytest.mark.parametrize("mode", MODES)
def test_person_walks_past_a_parked_car(program, mode):
    """The box of the person is all inside the box of the car."""
    room = Room(mode)
    car = room.box(0.1, 0.3, 0.8, 0.6)
    steps = room.quiet(8, (3, car), boxes=(("car", 0.95, car),))
    for x in (0.2, 0.3, 0.4, 0.5, 0.6):
        person = room.box(x, 0.35, 0.12, 0.5)
        boxes = (("car", 0.95, car), ("person", 0.7, person))
        steps.append(Step(room.frame((3, car), (1, person)), boxes))
    said = run(program, steps)
    assert all(s.who == PERSON for s in said[8:]) and said[-1].mark == "person"


@pytest.mark.parametrize("mode", MODES)
def test_dog_runs_around_a_person(program, mode):
    """Both move, and their boxes cover each other for a while."""
    room, steps = Room(mode), []
    for n, x in enumerate((0.1, 0.2, 0.3, 0.4, 0.5)):
        person, dog = room.box(x, 0.2, 0.2, 0.7), room.box(x - 0.1 + 0.1 * n, 0.7, 0.2, 0.15)
        boxes = (("person", 0.8, person), ("dog", 0.7, dog))
        steps.append(Step(room.frame((1, person), (2, dog)), boxes))
    assert run(program, [*room.quiet(), *steps])[-1].mark == "person-animal"


def test_one_thing_with_two_names(program):
    room, steps = Room((800, 800)), []
    for x in PLACES:
        box = room.box(x, 0.5, 0.25, 0.3)
        wider = (box[0] - 9, box[1] - 30, box[2] + 9, box[3])
        names = (("person", 0.55, wider), ("dog", 0.8, box), ("cat", 0.6, wider))
        steps.append(Step(room.frame((1, box)), names))
    said = run(program, [*room.quiet(), *steps])
    assert all(s.who == ANIMAL for s in said[8:])


def test_one_wrong_name_does_not_get_into_the_mark(program):
    room = Room((800, 800))
    steps = walk(room, "dog", size=(0.25, 0.3), y=0.5)
    name, score, box = steps[0].boxes[0]
    steps[0].boxes = (("person", 0.95, box),)
    said = run(program, [*room.quiet(), *steps])
    assert [s.who for s in said[8:]] == [PERSON, ANIMAL, ANIMAL, ANIMAL]
    # While nobody was seen twice, it is the one of whom the model is most certain.
    assert [s.mark for s in said[8:]] == ["person", "person", "animal", "animal"]
    assert (name, score) == ("dog", 0.8)


def test_next_alarm_starts_with_a_clean_mark(program):
    room = Room((800, 800))
    pause = [Step(after_ms=QUIET_S * 1000)]
    said = run(program, [*room.quiet(), *walk(room, "person"), *pause, *walk(room, "bus", seed=3)])
    assert said[12].over and said[12].mark == "person"
    assert said[-1].mark == "vehicle"


def test_more_boxes_than_are_looked_at(program):
    room = Room((800, 800))
    step = walk(room, "person", places=[0.1])[0]
    step.boxes = (("chair", 0.9, (0, 0, 50, 50)),) * 10 + step.boxes
    empty = ("person", 0.9, (10, 10, 10, 10))
    wrong = ("person", 0.9, (700, 700, 100, 100))
    said = run(program, [*room.quiet(boxes=(empty, wrong)), step])
    assert said[-1].cells and not any(s.on for s in said)


# ---------- the siren ----------


@pytest.mark.parametrize(
    "loud, name, sounds",
    [(ALL, "cat", True), (PERSON, "cat", False), (PERSON, "person", True), (0, "person", False)],
)
def test_siren_is_for_the_chosen_ones(program, loud, name, sounds):
    room = Room((800, 800))
    said = run(program, [*room.quiet(), *walk(room, name)], loud)
    assert all(s.on and s.siren is sounds for s in said[8:])


def test_person_comes_after_the_cat(program):
    """The cat is not loud. The siren starts when the person is seen, in the same alarm."""
    room = Room((800, 800))
    steps = [*room.quiet(), *walk(room, "cat", (0.2, 0.2), 0.7), *walk(room, "person", seed=5)]
    said = run(program, steps, PERSON)
    assert not any(s.siren for s in said[:12]) and all(s.siren for s in said[12:])


def test_button_during_an_alarm(program):
    """Silence until the next alarm, and this one goes on."""
    room = Room((800, 800))
    steps = [*room.quiet(), *walk(room, "person"), *walk(room, "person", seed=4)]
    steps[9].button = OFF
    steps += [Step(after_ms=QUIET_S * 1000), *walk(room, "person")]
    said = run(program, steps)
    assert said[8].siren and not any(s.siren for s in said[9:17])
    assert all(s.on for s in said[8:16]) and said[16].over
    assert all(s.siren for s in said[17:])


def test_button_without_an_alarm(program):
    """It sounds until it is turned off, also after an alarm that came and went."""
    room = Room((800, 800))
    steps = [*room.quiet(), *walk(room, "person"), Step(after_ms=QUIET_S * 1000), Step(), Step()]
    steps[3].button = ON
    steps[14].button = OFF
    said = run(program, steps)
    assert [s.siren for s in said] == [False] * 3 + [True] * 11 + [False]
    again = run(program, [Step(button=ON), Step(button=OFF), *room.quiet(), *walk(room, "person")])
    assert [s.siren for s in again[:2]] == [True, False] and again[-1].siren


def test_button_back_on_during_an_alarm(program):
    room = Room((800, 800))
    steps = [*room.quiet(), *walk(room, "person")]
    steps[9].button, steps[11].button = OFF, ON
    assert [s.siren for s in run(program, steps)[8:]] == [True, False, False, True]


# ---------- the files ----------


def test_knows_nothing_about_the_hardware():
    allowed = {"alarm.h", "motion.h", "stdbool.h", "stddef.h", "stdint.h", "string.h"}
    for name in ("alarm.c", "alarm.h"):
        text = (SOURCE / name).read_text(encoding="utf-8")
        assert set(re.findall(r'#include [<"](.+?)[>"]', text)) <= allowed


def test_modes_are_those_of_the_camera():
    """A new mode of the camera must get into these tests."""
    text = (SOURCE.parent / "sdkconfig.defaults").read_text(encoding="utf-8")
    found = re.findall(r"^CONFIG_CAMERA_OV5647_MIPI_RAW\d+_(\d+)X(\d+)_.*=y", text, re.M)
    assert {(int(w), int(h)) for w, h in found} == set(MODES)
