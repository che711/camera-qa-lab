"""Records what the camera sees in many rooms: frames for choosing how to find motion.

    python -m stand.guard.record tune              # 60 rooms, about 55 minutes
    python -m stand.guard.record check             # 100 rooms, about an hour and a half
    python -m stand.guard.record check --live 20   # 20 visits in real time, about 6 minutes
    python -m stand.guard.record tune --into out/guard/<run>   # goes on after a break

The rooms and what happens in them are in ``rooms.py``. The figure is moved a step, then the camera
takes a frame, not compressed, and looks for objects in it, about a second per frame. So every frame
comes with the boxes of the model that runs on the chip, and it is known what is in it.

In every room, by parts:

* ``empty``: nobody is there; then two seconds of the video, to compare it with these frames;
* ``comes``: somebody comes in, ``gone``: has left;
* ``thing``: a thing moves, ``rests``: it has stopped;
* ``still``: somebody who stood there from the start and does not move; the room is shown anew;
* ``lamp``, ``dim``: near him a lamp is turned on, then the light is turned down, ``light``: the
  light is as before;
* ``dark``: with the same figure it gets darker and darker, down to black.

Half of the rooms are shot with the fixed exposure, half with the automatic one. The settings of the
camera and the backlight of the TestCard are put back at the end.

A run is a folder in ``out/guard``, 0.4 GB for ten rooms: ``run.json``; for every room a folder with
the frames (``000.png``), ``frames.jsonl`` with what was in them and what the model found, and the
video, ``video.mjpeg`` with its times in ``video.jsonl``; ``screen.json`` says where the screen is.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from http.client import HTTPException
from pathlib import Path
from threading import Event, Thread
from typing import Any

import cv2
import numpy as np

from stand.common import login
from stand.common.results import new_run_id, stand_commit
from stand.detection import camera as lens
from stand.detection import chip, coco, screen
from stand.guard import rooms, scene
from stand.guard.rooms import AUTO, FIXED, Visit
from stand.video.camera import Camera

RUNS = Path("out/guard")
EMPTY_FRAMES = 8
COMING_FRAMES = 10
THING_FRAMES = 6
STILL_FRAMES = 8
SWING = 12  # pixels to each side
VIDEO_S = 2.0
# After a new room the exposure that the camera chooses itself needs a moment.
SETTLE_S = {FIXED: 0.3, AUTO: 1.0}
# Backlight and veil, %. With the automatic exposure the model still sees people at 1 % of the
# backlight, so then a black veil covers the picture.
DARKER = {
    FIXED: ((20, 0), (10, 0), (6, 0), (4, 0), (3, 0), (2, 0), (1, 0), (1, 100)),
    AUTO: ((10, 0), (3, 0), (1, 0), (1, 40), (1, 60), (1, 75), (1, 88), (1, 100)),
}
LAMP = (190, 230, 255)  # a warm light, BGR
LAMP_STRENGTH = 0.5  # how opaque the light is next to the lamp
CROSSINGS = (3.0, 4.5, 6.0)  # seconds, for the visits in real time
QUIET_S = 3.0  # nobody is there before and after such a visit


@dataclass
class Step:
    """What to do before a frame and what is in it then."""

    part: str
    act: Callable[[], Any]
    facts: dict[str, Any] = field(default_factory=dict)
    wait: float = 0


class Board:
    """The TestCard."""

    def __init__(self, url: str) -> None:
        self.url = url

    def post(self, path: str, body: bytes = b"") -> dict[str, Any]:
        return json.loads(coco.request(f"{self.url}/api/{path}", "POST", body))

    def room(self, view: np.ndarray) -> None:
        options = [cv2.IMWRITE_JPEG_QUALITY, 92]
        options += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]
        coco.show(self.url, "room", cv2.imencode(".jpg", view, options)[1].tobytes())

    def put(self, x: int, y: int) -> None:
        """The figure is there at once."""
        now = self.post(f"move?from_x={x}&from_y={y}&x={x}&y={y}&ms=0")["scene"]
        if not now or (now["x"], now["y"]) != (x, y):
            raise RuntimeError(f"the figure must be at {x}, {y}, and the board says {now}")

    def figure(self, image: bytes, x: int, y: int) -> None:
        self.post("figure", image)
        self.put(x, y)

    def light(self, percent: int) -> None:
        self.post(f"brightness?percent={percent}")


def lamp(side: str) -> bytes:
    """A light that is strong next to one side of the room and fades to the other one."""
    w, h = coco.VIEW
    rows, columns = np.mgrid[0:h, 0:w].astype(np.float32)
    far = np.hypot(columns - (0 if side == "left" else w), rows - h / 3) / w
    image = np.zeros((h, w, 4), np.uint8)
    image[..., :3] = LAMP
    image[..., 3] = np.round(255 * LAMP_STRENGTH * np.exp(-((1.3 * far) ** 2)))
    return cv2.imencode(".png", image)[1].tobytes()


def veil(percent: int) -> bytes:
    image = np.zeros((coco.VIEW[1], coco.VIEW[0], 4), np.uint8)
    image[..., 3] = round(255 * percent / 100)
    return cv2.imencode(".png", image)[1].tobytes()


def way(visit: Visit, width: int) -> list[int]:
    """Where the left edge of who comes in is, frame by frame, until they have left."""
    places = []
    for n in range(1, COMING_FRAMES + 1):
        x = n * visit.step - width if visit.to_right else coco.VIEW[0] - n * visit.step
        if not -width < x < coco.VIEW[0]:
            break
        places.append(x)
    return places


def thing_way(visit: Visit, width: int) -> list[int]:
    x = visit.thing_x
    if visit.way == "put":
        return [x] * THING_FRAMES
    if visit.way == "swings":
        return [x + SWING * d for d in (1, 0, -1, 0, 1, 0)][:THING_FRAMES]
    start = -width // 2
    return [start + (x - start) * n // (THING_FRAMES - 1) for n in range(THING_FRAMES)]


def steps(visit: Visit, board: Board) -> Iterator[Step]:
    """Everything that happens in a room, a frame after every step."""
    view = rooms.room(visit.room)
    settle = SETTLE_S[visit.exposure]
    nothing = lambda: None  # noqa: E731

    yield Step("empty", lambda: board.room(view), {"new_room": True}, settle)
    for _ in range(EMPTY_FRAMES - 1):
        yield Step("empty", nothing)
    yield Step("video", nothing)

    def moves(part: str, figure: rooms.Figure, places: list[int]) -> Iterator[Step]:
        image, y = rooms.png(figure), figure.bottom - figure.height
        w, h = scene.size_of(image)
        for n, x in enumerate(places):
            first = (lambda x=x: board.figure(image, x, y)) if n == 0 else None
            act = first or (lambda x=x: board.put(x, y))
            yield Step(part, act, {"who": figure.who, "at": [x, y, w, h]})

    gone = lambda: board.put(-1000, 0)  # noqa: E731
    width = scene.size_of(rooms.png(visit.comes))[0]
    yield from moves("comes", visit.comes, way(visit, width))
    yield Step("gone", gone)
    width = scene.size_of(rooms.png(visit.thing))[0]
    places = thing_way(visit, width)
    yield from moves("thing", visit.thing, places)
    h = visit.thing.height
    there = {"who": visit.thing.who, "at": [places[-1], visit.thing.bottom - h, width, h]}
    for _ in range(2):
        yield Step("rests", nothing, there)

    image = rooms.png(visit.stands)
    top = visit.stands.bottom - visit.stands.height
    there = {"who": visit.stands.who, "at": [visit.stands_x, top, *scene.size_of(image)]}
    with_figure = rooms.put(view, image, visit.stands_x, top)
    yield Step("still", lambda: board.room(with_figure), {**there, "new_room": True}, settle)
    for _ in range(STILL_FRAMES - 1):
        yield Step("still", nothing, there)
    yield Step("lamp", lambda: board.figure(lamp(visit.lamp), 0, 0), there)
    yield Step("lamp", nothing, there)
    yield Step("light", gone, there)
    yield Step("light", nothing, there)
    yield Step("dim", lambda: board.light(visit.dim), {**there, "backlight": visit.dim})
    yield Step("dim", nothing, {**there, "backlight": visit.dim})
    yield Step("light", lambda: board.light(100), there)
    yield Step("light", nothing, there)
    for backlight, percent in DARKER[visit.exposure]:
        light = lambda b=backlight: board.light(b)  # noqa: E731
        act = (lambda p=percent: board.figure(veil(p), 0, 0)) if percent else light
        yield Step("dark", act, {**there, "backlight": backlight, "veil": percent}, 0.2)


class Shooter:
    """Takes frames one after another and does the next step while a frame is on its way."""

    def __init__(self, camera: str) -> None:
        self.camera = camera
        self.pool, self.files = ThreadPoolExecutor(1), ThreadPoolExecutor(3)

    def _act(self, step: Step) -> None:
        step.act()
        time.sleep(step.wait)

    def room(self, every: Iterator[Step], folder: Path) -> list[dict[str, Any]]:
        lines: list[dict[str, Any]] = []
        saved: list[Future[None]] = []
        ready = self.pool.submit(self._act, step := next(every))
        while step:
            ready.result()
            if step.part == "video":
                self.video(folder)
                step = next(every)
                self._act(step)
            body = coco.request(f"{self.camera}/api/detect/capture?cores=2", "POST", b"")
            facts = json.loads(body)
            following = next(every, None)
            # A step is done only after its frame was taken, never before.
            ready = self.pool.submit(self._act, following) if following else ready
            if following and following.part == "video":
                ready.result()
            raw = coco.request(f"{self.camera}/api/detect/frame?id={facts['frame_id']}")
            frame = lens.rgb(raw, facts["width"], facts["height"])
            saved.append(self.files.submit(self._save, folder / f"{len(lines):03d}.png", frame))
            boxes = [
                {"class": d["class"], "score": d["score"], "box": d["box"]}
                for d in facts["detections"]
            ]
            line = {"n": len(lines), "part": step.part, **step.facts}
            lines.append(line | {"camera_us": facts["camera_us"], "boxes": boxes})
            step = following
        for one in saved:
            one.result()
        return lines

    @staticmethod
    def _save(path: Path, frame: np.ndarray) -> None:
        if not cv2.imwrite(str(path), frame[:, :, ::-1], [cv2.IMWRITE_PNG_COMPRESSION, 1]):
            raise RuntimeError(f"cannot write {path}")

    def video(self, folder: Path) -> None:
        video_file, times_file = folder / "video.mjpeg", folder / "video.jsonl"
        with video_file.open("wb") as out, times_file.open("w") as times:
            start = time.monotonic()
            for jpeg, facts in video(self.camera):
                times.write(json.dumps({"at": out.tell(), "size": len(jpeg), **facts}) + "\n")
                out.write(jpeg)
                if time.monotonic() - start > VIDEO_S:
                    break


def video(camera: str) -> Iterator[tuple[bytes, dict[str, Any]]]:
    """The frames of /stream: JPEG, its number and the time when the camera took it."""
    with login.urlopen(f"{camera}/stream") as response:
        while True:
            head: dict[str, str] = {}
            while (line := response.readline().strip()) or not head:
                name, colon, value = line.decode().partition(":")
                if colon:
                    head[name.lower()] = value.strip()
            jpeg = response.read(int(head["content-length"]))
            yield (
                jpeg,
                {
                    "seq": int(head["x-seq"]),
                    "camera_us": int(head["x-timestamp-us"]),
                    "came_us": time.time_ns() // 1000,
                },
            )


@contextmanager
def kept(camera: str, board: Board) -> Iterator[dict[str, Any]]:
    """Inside ``with`` the settings of both boards may be changed. Gives what they were."""
    from stand.video.boards import settings_kept
    from stand.video.pattern.testcard import open_measure

    light = json.loads(coco.request(f"{board.url}/api/status"))["brightness"]
    device = Camera(camera)
    with settings_kept(device):
        try:
            yield {"camera": device.settings(), "testcard": {"brightness": light}}
        finally:
            board.light(light)
            open_measure(board.url)


def find_screen(camera: str, board: Board, folder: Path) -> None:
    """With the fixed exposure: with the other one the tags are too bright."""
    Camera(camera).change({"fixed_color": True})
    board.light(100)
    screen.save(screen.look(camera, board.url), folder)


def record(camera: str, board: Board, visits: list[Visit], folder: Path) -> None:
    shooter, exposure, started = Shooter(camera), None, time.monotonic()
    done = 0
    for n, visit in enumerate(visits):
        place = folder / str(visit.room)
        if (place / "frames.jsonl").exists():
            continue
        for attempt in range(1, lens.ATTEMPTS + 1):
            shutil.rmtree(place, ignore_errors=True)
            place.mkdir(parents=True)
            try:
                if exposure != visit.exposure or n % rooms.BLOCK == 0 or not done:
                    find_screen(camera, board, folder)
                    Camera(camera).change({"fixed_color": visit.exposure == FIXED})
                    exposure = visit.exposure
                shutil.copy(folder / screen.PLACE_FILE, place)
                board.light(100)
                lines = shooter.room(steps(visit, board), place)
                break
            except (OSError, HTTPException, RuntimeError) as e:
                print(f"room {visit.room}, attempt {attempt} of {lens.ATTEMPTS}: {e}", flush=True)
                exposure = None
                time.sleep(chip.PAUSE_S)
                if attempt == lens.ATTEMPTS:
                    raise
        board.light(100)
        text = "".join(json.dumps(line) + "\n" for line in lines)
        (place / "frames.jsonl").write_text(text, encoding="utf-8")
        done += 1
        passed = (time.monotonic() - started) / done
        left = sum(not (folder / str(v.room) / "frames.jsonl").exists() for v in visits)
        print(
            f"{n + 1} of {len(visits)}: room {visit.room}, {len(lines)} frames, "
            f"{passed:.0f} s per room, {passed * left / 60:.0f} min left",
            flush=True,
        )


# ---------- in real time ----------


def some(visits: list[Visit], count: int) -> list[Visit]:
    """Evenly over the group, and of every kind: the list goes person, car, person, cat, dog."""
    step = len(visits) // count
    return [visits[k * step + k % step] for k in range(count)]


def live(camera: str, board: Board, visits: list[Visit], folder: Path) -> None:
    """Visits from the video, the model of the camera looks for objects at the same time."""
    exposure = None
    for n, visit in enumerate(visits):
        place = folder / f"live_{visit.room}"
        place.mkdir()
        if exposure != visit.exposure:
            find_screen(camera, board, folder)
            Camera(camera).change({"fixed_color": visit.exposure == FIXED})
            exposure = visit.exposure
        shutil.copy(folder / screen.PLACE_FILE, place)
        image, y = rooms.png(visit.comes), visit.comes.bottom - visit.comes.height
        w, h = scene.size_of(image)
        seconds = CROSSINGS[n % len(CROSSINGS)]
        board.room(rooms.room(visit.room))
        board.post("figure", image)
        time.sleep(SETTLE_S[visit.exposure])
        stop, answers, moves = Event(), [], {}

        def look(stop: Event = stop, answers: list[dict[str, Any]] = answers) -> None:
            while not stop.is_set():
                body = coco.request(f"{camera}/api/detect/capture?cores=1", "POST", b"")
                facts = json.loads(body)
                answers.append({"camera_us": facts["camera_us"], "boxes": facts["detections"]})

        def go(
            moves: dict[str, Any] = moves,
            y: int = y,
            w: int = w,
            seconds: float = seconds,
            to_right: bool = visit.to_right,
        ) -> None:
            time.sleep(QUIET_S)
            start, end = (-w, coco.VIEW[0]) if to_right else (coco.VIEW[0], -w)
            scene.move(board.url, (end, y), seconds, (start, y))
            moves.update(scene.wait(board.url, seconds))

        helpers = [Thread(target=look), Thread(target=go)]
        start = time.monotonic()
        with (place / "video.mjpeg").open("wb") as out, (place / "video.jsonl").open("w") as times:
            for m, (jpeg, facts) in enumerate(video(camera)):
                if m == 0:
                    for helper in helpers:
                        helper.start()
                times.write(json.dumps({"at": out.tell(), "size": len(jpeg), **facts}) + "\n")
                out.write(jpeg)
                if time.monotonic() - start > 2 * QUIET_S + seconds + 1:
                    break
        stop.set()
        for helper in helpers:
            helper.join()
        facts = {"visit": asdict(visit), "seconds": seconds, "size": [w, h], "y": y, "scene": moves}
        (place / "visit.json").write_text(json.dumps(facts | {"answers": answers}) + "\n")
        seen = (moves["left_us"] - moves["entered_us"]) / 1e6
        print(f"{n + 1} of {len(visits)}: {visit.comes.who} in sight for {seen:.1f} s", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record what the camera sees in many rooms")
    parser.add_argument("group", choices=rooms.GROUPS)
    parser.add_argument("--live", type=int, metavar="N", help="only N visits in real time")
    parser.add_argument("--first", type=int, metavar="N", help="only the first N rooms")
    parser.add_argument("--into", type=Path, help="go on with this run")
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    args = parser.parse_args(argv)
    # Here, not at the top: these modules bring the whole video part of the stand with them.
    from stand.video.boards import only_run
    from stand.video.run import find_camera, resolve

    visits = [v for v in rooms.read() if v.group == args.group][: args.first]
    if args.live:
        visits = some(visits, args.live)
    try:
        camera, board = find_camera(args.camera), Board(resolve(args.testcard)[1])
        with only_run(camera), kept(camera, board) as before:
            run_id = new_run_id()
            name = f"{run_id.replace(':', '-')}_{args.group}{'_live' if args.live else ''}"
            folder = args.into or RUNS / name
            folder.mkdir(parents=True, exist_ok=True)
            fw = json.loads(coco.request(f"{camera}/api/status"))["fw"]
            card = json.loads(coco.request(f"{board.url}/api/status"))
            facts = {
                "run_id": run_id,
                "commit": stand_commit(),
                "group": args.group,
                "list": rooms.VISITS.name,
                "model": chip.chip_model(chip.running(camera)),
                "firmware": {"version": fw["version"], "built": fw["built"]},
                "testcard": {"firmware": card["firmware"]},
                "before": before,
            }
            if not args.into:
                (folder / "run.json").write_text(json.dumps(facts, indent=2) + "\n")
            print(folder, flush=True)
            (live if args.live else record)(camera, board, visits, folder)
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
