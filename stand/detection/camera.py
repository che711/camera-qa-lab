"""The model behind the lens: the TestCard shows a picture, the camera shoots it and finds objects.

    python -m stand.detection.camera                        # hil-v1, 600 pictures, 18 minutes
    python -m stand.detection.camera --dataset smoke-v1     # 50 pictures, to see that it works

One run gives two of the four measurements, both on the same frames:

* ``camera_chip``: the camera takes a frame and runs its model on it, as it does in real life;
* ``camera_pc``: the camera sends the same frame, not compressed, and the computer runs its model.

The other two, ``file_pc`` and ``file_chip``, come from ``run.py`` and ``chip.py``. All the four are
put together by ``stand.detection.losses``.

What makes a run valid:

* the screen stood still: it is found by its tags before the first picture and after the last one,
  see ``screen.py``;
* the frame has the picture that was sent and not the one before it: every frame is compared with
  both;
* nobody changed the settings of the boards on the way.

The model gets only the part of the frame with the picture, otherwise the objects would be too
small. Its boxes are moved from the frame back to the picture, so the right answers and all the
other programs are the same as for pictures from files.

A run is two folders in ``out/detection`` with the same files as in ``run.py``, one for each
measurement. ``chip.json`` compares the two models, as in ``chip.py``. With ``--frames`` the frames
are kept too, in a third folder: 0.3 GB for hil-v1. ``screen.json`` next to them says where the
screen was, ``screen.saved`` reads it.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from http.client import HTTPException
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from stand.common.results import new_run_id, stand_commit
from stand.detection import chip, coco, model, run, screen, sets
from stand.detection.chip import Answer
from stand.detection.detector import Detection, Detector, Settings
from stand.detection.screen import Place

ON_CHIP, ON_PC = "camera_chip", "camera_pc"
ATTEMPTS = 3

# Is it the right picture. The frame and the picture are compared by the average colours of squares.
# On 30 December 2026 a frame was 7 of 255 away from its own picture, 12 at most, and 67 away from
# another one, 21 at least. Of the squares that differ from the picture before, up to 5 % were
# nearer to that one.
SQUARE = 8  # pixels of the screen
MAX_DIFFERENCE = 20.0
OTHER_COLOUR = 40  # squares of two pictures that are closer than this say nothing
MAX_OLD_PCT = 10.0  # more than this: the picture before is still there, at least in part


@dataclass(frozen=True)
class Part:
    """The rectangle of the frame that the model gets."""

    x: int
    y: int
    w: int
    h: int

    @property
    def query(self) -> str:
        return f"x={self.x}&y={self.y}&w={self.w}&h={self.h}"

    def of(self, frame: np.ndarray) -> np.ndarray:
        return frame[self.y : self.y + self.h, self.x : self.x + self.w]

    def inside(self, d: Detection) -> Detection:
        """The same box counted from the corner of the part."""
        left, top, right, bottom = d.box
        return replace(d, box=(left - self.x, top - self.y, right - self.x, bottom - self.y))


@dataclass(frozen=True, eq=False)
class Shot:
    """One picture after the camera has seen it."""

    id: int
    size: tuple[int, int]  # width and height of the picture on the screen
    part: Part
    frame: np.ndarray  # RGB
    answer: Answer  # the boxes are counted from the corner of the part
    difference: float  # between the frame and the picture
    attempts: int


def rgb(frame: bytes, width: int, height: int) -> np.ndarray:
    """RGB565 → RGB. The new low bits are zeros: the model of the camera gets the same colours."""
    if len(frame) != width * height * 2:
        raise RuntimeError(f"the camera sent {len(frame)} bytes instead of {width}×{height}×2")
    v = np.frombuffer(frame, "<u2").reshape(height, width)
    return np.dstack([v >> 8 & 0xF8, v >> 3 & 0xFC, v << 3 & 0xF8]).astype(np.uint8)


def part_of(place: Place, width: int, height: int) -> Part:
    """The smallest rectangle of the frame with the whole picture in it.

    The sides of the picture are a bit bent by the lens, so there are more points than the corners.
    """
    along = np.linspace(0, 1, 9)
    sides = [np.column_stack([along * width, np.full(9, y)]) for y in (0, height)]
    sides += [np.column_stack([np.full(9, x), along * height]) for x in (0, width)]
    points = place.picture(width, height, np.concatenate(sides))
    left, top = np.floor(points.min(axis=0)).astype(int).clip(0).tolist()
    right, bottom = np.minimum(np.ceil(points.max(axis=0)).astype(int), place.size).tolist()
    return Part(left, top, right - left, bottom - top)


def on_picture(place: Place, part: Part, size: tuple[int, int], d: Detection) -> Detection:
    """A box in the part of the frame → the same box in the picture.

    The picture is turned a little in the frame, so the middles of the sides are moved: with the
    corners every box would grow.
    """
    left, top, right, bottom = np.add(d.box, (part.x, part.y) * 2)
    x, y = (left + right) / 2, (top + bottom) / 2
    middles = place.to_picture(*size, [(left, y), (x, top), (right, y), (x, bottom)])
    ends = np.array([middles[0, 0], middles[1, 1], middles[2, 0], middles[3, 1]])
    return replace(d, box=tuple(ends.clip(0, [*size, *size]).round(2).tolist()))


def capture(camera: str, part: Part, cores: int = 1) -> tuple[np.ndarray, Answer]:
    """A new frame, RGB, and what the model of the camera has found in this part of it."""
    url = f"{camera}/api/detect/capture?{part.query}&cores={cores}&raw=1"
    body = coco.request(url, "POST", b"")
    facts, answer = json.loads(body.partition(b"\n")[0]), chip.parse(body)
    frame = coco.request(f"{camera}/api/detect/frame?id={facts['frame_id']}")
    boxes = [part.inside(d) for d in answer.detections]
    return rgb(frame, facts["width"], facts["height"]), replace(answer, detections=boxes)


def squares(view: np.ndarray) -> np.ndarray:
    """The visible part of the screen, RGB → the average colours of its squares."""
    width, height = coco.VIEW
    small = cv2.resize(view, (width // SQUARE, height // SQUARE), interpolation=cv2.INTER_AREA)
    return small.astype(float)


def drawn(image: np.ndarray) -> np.ndarray:
    """What the TestCard must show for this picture."""
    height, width = image.shape[:2]
    left, top = screen.corner(width, height)
    view = np.zeros((coco.VIEW[1], coco.VIEW[0], 3), np.uint8)
    view[top : top + height, left : left + width] = image
    return view


def places(place: Place) -> np.ndarray:
    """For every pixel of the screen, where it is in the frame: a map for ``seen``."""
    width, height = coco.VIEW
    rows, columns = np.mgrid[0:height, 0:width] + 0.5
    points = place.to_frame(np.column_stack([columns.ravel(), rows.ravel()])) - 0.5
    return points.reshape(height, width, 2).astype(np.float32)


def seen(frame: np.ndarray, where: np.ndarray) -> np.ndarray:
    """What the TestCard really shows. ``where`` is from ``places``."""
    return cv2.remap(frame, where, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def wrong_picture(now: np.ndarray, sent: np.ndarray, before: np.ndarray | None) -> str | None:
    """Why the frame has not the picture that was sent, None: it has. All three are ``squares``."""
    difference = np.abs(now - sent).mean()
    if difference > MAX_DIFFERENCE:
        return f"the frame differs from the picture by {difference:.0f} of 255"
    if before is not None:
        differ = np.abs(sent - before).mean(axis=2) > OTHER_COLOUR
        old = np.abs(now - before).mean(axis=2) < np.abs(now - sent).mean(axis=2)
        if differ.any() and (share := 100 * old[differ].mean()) > MAX_OLD_PCT:
            return f"{share:.0f} % of the screen still has the picture before"
    return None


def shots(
    camera: str, testcard: str, files: dict[int, Path], place: Place, cores: int
) -> Iterator[Shot]:
    where = places(place)
    before: np.ndarray | None = None

    def one(item: tuple[int, Path]) -> Shot:
        nonlocal before
        number, path = item
        jpeg = coco.for_screen(path.read_bytes())
        image = run.decoded(jpeg)
        height, width = image.shape[:2]
        part, sent = part_of(place, width, height), squares(drawn(image))
        for attempt in range(1, ATTEMPTS + 1):
            try:
                coco.show(testcard, f"hil-{number}", jpeg)
                frame, answer = capture(camera, part, cores)
            except (OSError, HTTPException, RuntimeError) as e:
                problem = str(e)
                time.sleep(chip.PAUSE_S)
            else:
                now = squares(seen(frame, where))
                problem = wrong_picture(now, sent, before)
                if not problem:
                    before, difference = sent, float(np.abs(now - sent).mean())
                    return Shot(number, (width, height), part, frame, answer, difference, attempt)
            print(f"\npicture {number}, attempt {attempt} of {ATTEMPTS}: {problem}")
        raise RuntimeError(f"picture {number}: {problem}")

    return chip.ahead(one, files.items())


def boards(camera: str, testcard: str) -> dict[str, Any]:
    """The settings that the answers depend on, for run.json."""
    now = json.loads(coco.request(f"{camera}/api/settings"))
    settings = {name: now[name] for name in ("mode", "fixed_color", "vflip", "hmirror")}
    if not now["fixed_color"]:  # otherwise these four have no effect
        settings |= {name: control.get("value") for name, control in now["controls"].items()}
    status = json.loads(coco.request(f"{testcard}/api/status"))
    shown = {name: status[name] for name in ("firmware", "brightness")}
    return {"camera": settings, "testcard": shown}


def run_camera(
    camera: str,
    testcard: str,
    name: str,
    cores: int = 1,
    keep_frames: bool = False,
    out: Path = run.RUNS,
    computer: Path | None = None,
) -> list[Path]:
    """Returns the folders of both measurements, the camera first. ``computer``: as in run_chip."""
    slot, path, files = chip.running(camera), computer or model.fetch(), sets.fetch(name)
    run_id, started = new_run_id(), time.monotonic()
    folder = f"{run_id.replace(':', '-')}_{name}"
    frames = out / f"{folder}_frames"
    if keep_frames:
        frames.mkdir(parents=True)
    conditions = boards(camera, testcard)
    place = screen.look(camera, testcard)
    if keep_frames:
        screen.save(place, frames)
    comparison = chip.Comparison(Detector(path), cores)
    lines: dict[str, list[dict[str, Any]]] = {ON_CHIP: [], ON_PC: []}
    differences, again = [], []
    with closing(shots(camera, testcard, files, place, cores)) as source:
        for shot in source:
            ours = comparison.add(shot.id, shot.part.of(shot.frame), shot.answer)
            for scenario, found in ((ON_CHIP, shot.answer.detections), (ON_PC, ours)):
                boxes = [on_picture(place, shot.part, shot.size, d) for d in found]
                lines[scenario].append(run.line(shot.id, *shot.size, boxes))
            differences.append(shot.difference)
            again += [shot.id] if shot.attempts > 1 else []
            if keep_frames:
                file = str(frames / f"{shot.id:012d}.png")
                cv2.imwrite(file, shot.frame[:, :, ::-1], [cv2.IMWRITE_PNG_COMPRESSION, 1])
            print(f"\rcamera: {len(differences)} of {len(files)}", end="", flush=True)
    print()
    moved = screen.check_still(place, screen.look(camera, testcard))
    if (now := boards(camera, testcard)) != conditions:
        raise RuntimeError(f"the settings of the boards were {conditions} and became {now}")
    firmware = json.loads(coco.request(f"{camera}/api/status"))["fw"]
    models = {ON_CHIP: chip.chip_model(slot), ON_PC: run.file_model(path)}
    conditions |= {
        "firmware": {"version": firmware["version"], "built": firmware["built"]},
        "screen": {
            # Falls when the camera is moved away: the distance without a ruler.
            "frame_px_in_screen_px": round(place.scale, 3),
            "moved_px": round(moved, 2),
            "limit_px": screen.MAX_SHIFT_PX,
        },
        "right_picture": {
            "difference_max": round(max(differences), 1),
            "limit": MAX_DIFFERENCE,
            "shown_again": again,
        },
        "dataset": run.dataset_info(name, len(files)),
        "picture": run.PICTURE,
        "settings": asdict(Settings()),
        "seconds": round(time.monotonic() - started, 1),
    }
    start = {"run_id": run_id, "commit": stand_commit()}
    folders = []
    for scenario, answers in lines.items():
        facts = {**start, "scenario": scenario, "model": models[scenario], **conditions}
        folders.append(run.save(out / f"{folder}_{scenario}", answers, facts))
    result = comparison.result()
    (folders[0] / chip.CHIP_FILE).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{len(files)} pictures in {conditions['seconds']} s, the screen moved by {moved:.2f} px")
    print(chip.table(result, len(files)))
    print(*folders, *([frames] if keep_frames else []), sep="\n")
    return folders


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the model on pictures behind the lens")
    parser.add_argument("--dataset", default=sets.HIL, help=", ".join(sets.SETS))
    parser.add_argument("--camera", default="http://p4cam.local", help="camera address")
    parser.add_argument("--testcard", default="http://tcard.local", help="TestCard address")
    parser.add_argument("--cores", type=int, choices=(1, 2), default=1)
    parser.add_argument("--frames", action="store_true", help="keep the frames, 0.5 MB each")
    args = parser.parse_args(argv)
    # Here, not at the top: these modules bring the whole video part of the stand with them.
    from stand.video.boards import only_run
    from stand.video.pattern.testcard import open_measure
    from stand.video.run import find_camera, resolve

    try:
        camera, testcard = find_camera(args.camera), resolve(args.testcard)[1]
        with only_run(camera):
            try:
                run_camera(camera, testcard, args.dataset, args.cores, args.frames)
            finally:
                open_measure(testcard)  # not a still picture: it would leave a trace on the screen
    except (OSError, HTTPException, RuntimeError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
