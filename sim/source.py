"""Stand-in for the camera filming the TestCard: draws the screen and sends it as an H.264 stream.

``ffmpeg`` does the encoding and sending: it runs as a separate process, takes the frames from stdin
and sends the video to the server over RTSP.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
import time
from types import TracebackType

from sim.testcard import HEIGHT, PERIOD_MS, WIDTH, draw
from stand.common.process import Background

FPS = 30  # like the P4 camera: faster than the tag changes, so every number gets into a frame


def shown_frame(camera_frame: int) -> int:
    """Which TestCard frame is on the screen when the camera takes its frame ``camera_frame``."""
    return camera_frame * 1000 // (FPS * PERIOD_MS)


def _ffmpeg(url: str) -> list[str]:
    raw = f"-f rawvideo -pixel_format gray -video_size {WIDTH}x{HEIGHT} -framerate {FPS} -i pipe:0"
    # zerolatency and baseline mean no B-frames: WebRTC cannot handle them. A key frame every
    # second: the viewer can only start from one.
    h264 = f"-c:v libx264 -preset veryfast -tune zerolatency -profile:v baseline -g {FPS}"
    out = "-pix_fmt yuv420p -f rtsp -rtsp_transport tcp"
    return ["ffmpeg", "-hide_banner", "-loglevel", "warning", *f"{raw} {h264} {out}".split(), url]


class Source:
    """Sends video to ``url`` until closed::

    with Source("rtsp://127.0.0.1:8554/camera"):
        ...
    """

    def __init__(self, url: str) -> None:
        # How many seconds each frame was behind schedule. Growing: the computer cannot keep up.
        self.late_s: list[float] = []
        self._ffmpeg = Background(_ffmpeg(url), stdin=subprocess.PIPE)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="source", daemon=True)

    def _run(self) -> None:
        start = time.monotonic()
        frame = 0
        # The time of each frame counts from the start: a delay of one does not shift the others.
        while not self._stop.wait(max(0.0, start + frame / FPS - time.monotonic())):
            try:
                self._ffmpeg.stdin.write(draw(shown_frame(frame)).tobytes())
            except OSError:
                return  # ffmpeg has exited, check() will show the reason
            self.late_s.append(time.monotonic() - start - frame / FPS)
            frame += 1

    @property
    def log(self) -> str:
        """The ffmpeg output, available after it has stopped."""
        return self._ffmpeg.log

    def check(self) -> None:
        """RuntimeError with the ffmpeg output if it has exited."""
        self._ffmpeg.check()

    def __enter__(self) -> Source:
        self._ffmpeg.__enter__()
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join(1)
        if not self._thread.is_alive():
            # While its input is open, ffmpeg waits for the next frame and ignores requests to exit.
            with contextlib.suppress(OSError):
                self._ffmpeg.stdin.close()
        self._ffmpeg.__exit__(exc_type, exc, tb)
        self._thread.join()
