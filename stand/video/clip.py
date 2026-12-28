"""A short clip for the report of ``make hil``: what the viewer saw with no loss and with losses.

The same seconds of two recordings go side by side, around the longest pause of the right one. The
clip is made after the measurement, from the frames that are already in memory. ``ffmpeg`` does the
encoding.
"""

from __future__ import annotations

import contextlib
import subprocess
from bisect import bisect_right
from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np

from stand.video.analyze.metrics import FREEZE_MS, freezes
from stand.video.analyze.tags import find_tag
from stand.video.run import ProfileRun

CLIP_FILE = "clip.mp4"  # in the run folder, next to metrics.jsonl
FPS = 25
SECONDS = 10
AROUND_S = 2  # a pause that does not fit into the clip: at least this much before and after it
RESULT_S = 1.5  # how long the length of the longest pause stays on the screen after it

# What is cut out of the frame, in pixels of the TestCard screen from the top left corner of the
# tag: the tag, the time and the date below it (measureTask in firmware/testcard/src/main.cpp).
# Only the screen gets into the clip: the run is published, and there may be a room around it.
TAG = 224
LEFT, TOP, RIGHT, BOTTOM = -40, -16, 264, 344
SCALE = 1.25
PICTURE = round((RIGHT - LEFT) * SCALE), round((BOTTOM - TOP) * SCALE)  # 380 × 450
FINE = 2  # the screen is cut out this many times bigger and then reduced: no moire

MARGIN, LINE = 12, 28
HEADER = 2 * LINE + 8  # all the text is above the picture: the player's buttons cover the bottom
WIDTH = 2 * PICTURE[0] + 3 * MARGIN
HEIGHT = HEADER + PICTURE[1] + MARGIN
PAPER, TEXT, MUTED, ALARM = (255, 255, 255), (25, 25, 25), (102, 102, 102), (61, 60, 220)  # BGR


def _text(image: np.ndarray, text: str, x: int, y: int, color: tuple, right: bool = False) -> None:
    """``x`` is the left edge of the text, with ``right`` the right one."""
    font, size, thick = cv2.FONT_HERSHEY_DUPLEX, 0.65, 1
    if right:
        x -= cv2.getTextSize(text, font, size, thick)[0][0]
    cv2.putText(image, text, (x, y), font, size, color, thick, cv2.LINE_AA)


class _Side:
    """One of the two recordings. Time is in seconds from its first frame."""

    def __init__(self, label: str, run: ProfileRun) -> None:
        if not run.pictures:
            raise RuntimeError(f"{label}: there are no frames")
        self.label = label
        self.seconds = (run.closed_us - run.started_us) / 1e6
        self._pictures = run.pictures
        self._arrived = [self._since(run, f.arrived_us) for f in run.frames]
        self.freezes = [
            (self._since(run, begin), self._since(run, end))
            for begin, end in freezes(run.frames, run.started_us, run.closed_us)
        ]
        self.longest = max(self.freezes, key=lambda f: f[1] - f[0], default=None)
        self._to_screen = self._find_screen()
        self._shown = -1, np.zeros((PICTURE[1], PICTURE[0], 3), np.uint8)

    @staticmethod
    def _since(run: ProfileRun, moment_us: int) -> float:
        return (moment_us - run.started_us) / 1e6

    def _decode(self, i: int) -> np.ndarray | None:
        return cv2.imdecode(np.frombuffer(self._pictures[i], np.uint8), cv2.IMREAD_COLOR)

    def _find_screen(self) -> np.ndarray:
        """From the camera frame to the picture in the clip. The camera does not move in a run."""
        for i in range(len(self._pictures)):
            image = self._decode(i)
            if image is not None and (found := find_tag(image)) is not None:
                corners = np.float32([[0, 0], [TAG, 0], [TAG, TAG], [0, TAG]])
                target = (corners - np.float32([LEFT, TOP])) * SCALE * FINE
                return cv2.getPerspectiveTransform(found[0], target)
        raise RuntimeError(f"{self.label}: the tag is not found, nothing to cut the screen out by")

    def picture(self, at: float) -> np.ndarray:
        """What was on the viewer's screen: the last frame that had arrived by then."""
        i = max(0, bisect_right(self._arrived, at) - 1)
        if i != self._shown[0]:
            image = self._decode(i)
            if image is None:  # a broken frame: the one before it stays on the screen
                return self._shown[1]
            size = PICTURE[0] * FINE, PICTURE[1] * FINE
            flat = cv2.warpPerspective(image, self._to_screen, size)
            self._shown = i, cv2.resize(flat, PICTURE, interpolation=cv2.INTER_AREA)
        return self._shown[1]

    def caption(self, at: float) -> str:
        """Counts a freeze while it goes on; the length of the longest one stays for a while."""
        if self.longest and 0 <= at - self.longest[1] < RESULT_S:
            return f"longest pause {self.longest[1] - self.longest[0]:.2f} s"
        for begin, end in self.freezes:
            if begin + FREEZE_MS / 1000 < at < end:
                return f"frozen {at - begin:.2f} s"
        return ""


def _window(left: _Side, right: _Side) -> tuple[float, float]:
    """Which seconds of both recordings to show: the longest pause on the right is in the middle."""
    begin, end = right.longest or (0.0, 0.0)
    total = min(left.seconds, right.seconds)
    length = min(max(SECONDS, end - begin + 2 * AROUND_S), total)
    start = min(max((begin + end - length) / 2, 0.0), total - length)
    return start, start + length


def clip_frames(
    left: tuple[str, ProfileRun], right: tuple[str, ProfileRun]
) -> Iterator[np.ndarray]:
    """The pictures of the clip, BGR. A side is its label and the recording."""
    sides = _Side(*left), _Side(*right)
    start, end = _window(*sides)
    for n in range(int((end - start) * FPS)):
        at = start + n / FPS
        image = np.full((HEIGHT, WIDTH, 3), PAPER, np.uint8)
        for i, side in enumerate(sides):
            x = MARGIN + i * (PICTURE[0] + MARGIN)
            image[HEADER : HEADER + PICTURE[1], x : x + PICTURE[0]] = side.picture(at)
            _text(image, side.label, x, LINE, TEXT)
            _text(image, f"{at:.2f} s", x + PICTURE[0], LINE, MUTED, right=True)
            _text(image, side.caption(at), x, 2 * LINE, ALARM)
        yield image


def write_clip(path: Path, left: tuple[str, ProfileRun], right: tuple[str, ProfileRun]) -> None:
    """RuntimeError if there is nothing to show or ``ffmpeg`` did not cope."""
    raw = f"-f rawvideo -pixel_format bgr24 -video_size {WIDTH}x{HEIGHT} -framerate {FPS} -i pipe:0"
    # yuv420p: browsers do not play the rest. faststart: the page starts it without reading it all.
    h264 = "-c:v libx264 -preset slow -crf 30 -pix_fmt yuv420p -movflags +faststart"
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *raw.split(), *h264.split()]
    part = path.with_name(f"part_{path.name}")
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE}
    try:
        with subprocess.Popen([*command, str(part)], **pipes) as ffmpeg:
            # If ffmpeg exits early, the reason is in its output.
            with contextlib.suppress(BrokenPipeError):
                for image in clip_frames(left, right):
                    ffmpeg.stdin.write(image.tobytes())
            errors = ffmpeg.communicate()[1].decode(errors="replace").strip()
        if ffmpeg.returncode:
            raise RuntimeError(f"ffmpeg exited with code {ffmpeg.returncode}: {errors}")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)
