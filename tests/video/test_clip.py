"""The clip for the report: which seconds it shows and what is written on it."""

import shutil
import subprocess
from functools import cache

import cv2
import numpy as np
import pytest

from stand.video import clip
from stand.video.analyze.check import LogCheck
from stand.video.analyze.metrics import ViewedFrame
from stand.video.analyze.tags import TagReading, tag_cells
from stand.video.clip import FPS, PICTURE, _Side, _window, clip_frames, write_clip
from stand.video.run import CLEAN, ProfileRun
from stand.video.test_loss_only import PAUSE_REPEATS, save_clip

START = 1_798_000_000_000_000  # computer clock, Unix
ROOM = (0, 0, 255)  # the camera sees a red room around the screen, BGR


@cache
def shot(tag: int) -> bytes:
    """A camera frame: the TestCard screen, white with a tag, in the middle of the room."""
    image = np.full((800, 800, 3), ROOM, np.uint8)
    image[10:790, 90:730] = 255  # 2 pixels of the camera per pixel of the screen
    image[60:508, 186:634] = 0
    cells = np.kron(tag_cells()[tag].astype(np.uint8) * 255, np.ones((56, 56), np.uint8))
    image[116:452, 242:578] = cells[..., None]
    return cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes()


def recording(*arrived_s: float, seconds: float = 30) -> ProfileRun:
    """Every frame has the next tag."""
    frames = [
        ViewedFrame(0, START + round(at * 1e6), TagReading(i, 0.0, 0.0))
        for i, at in enumerate(arrived_s)
    ]
    return ProfileRun(
        profile=CLEAN,
        frames=frames,
        opened_us=START - 100_000,
        closed_us=START + round(seconds * 1e6),
        step_starts_us=[START],
        breaks=0,
        check=LogCheck(0, 0, (0, 0), 0, 0),
        pictures=[shot(i) for i in range(len(frames))],
    )


def smooth(*pauses: tuple[float, float], seconds: float = 30) -> list[float]:
    """A frame every 0.1 s, except inside the pauses."""
    times = [n / 10 for n in range(round(seconds * 10))]
    return [t for t in times if not any(begin < t < end for begin, end in pauses)]


@pytest.mark.parametrize(
    ("pause", "window"),
    [
        ((14, 16), (10, 20)),  # in the middle
        ((1, 2), (0, 10)),  # close to the start of the recording
        ((28, 29), (20, 30)),  # close to the end
        ((5, 25), (3, 27)),  # longer than the clip
        (None, (0, 10)),  # the firmware is so good that there are no pauses
    ],
)
def test_longest_pause_is_in_the_clip(pause, window):
    # A shorter pause must not win.
    times = smooth(*filter(None, [pause, (12, 12.5) if pause == (14, 16) else None]))
    left, right = _Side("", recording(*smooth())), _Side("", recording(*times))
    assert _window(left, right) == pytest.approx(window)
    assert right.longest == (pytest.approx(pause) if pause else None)


def test_captions_and_pictures_follow_the_recording():
    run = recording(*smooth((14, 15.3)))
    side = _Side("", run)
    assert side.caption(13.95) == side.caption(14.15) == ""  # not a freeze yet
    assert side.caption(14.93) == "frozen 0.93 s"
    assert side.caption(15.35) == "longest pause 1.30 s"  # the number from the report
    assert f"{run.total.longest_freeze_ms / 1000:.2f}" == "1.30"
    assert side.caption(17) == ""
    before, still, after = (side.picture(at).copy() for at in (14.01, 15.29, 15.31))
    assert (before == still).all()
    assert (still != after).any()


def test_only_the_screen_gets_into_the_clip():
    picture = _Side("", recording(0, 1)).picture(0).astype(int)
    assert picture.shape == (PICTURE[1], PICTURE[0], 3)
    red = picture[..., 2] - picture[..., 1]
    assert red.max() < 60  # the room is red


def test_no_tag_no_clip():
    run = recording(0)
    run.pictures[0] = cv2.imencode(".jpg", np.zeros((800, 800, 3), np.uint8))[1].tobytes()
    with pytest.raises(RuntimeError, match="tag is not found"):
        next(clip_frames(("no loss", run), ("2 % loss", run)))
    with pytest.raises(RuntimeError, match="no frames"):
        next(clip_frames(("no loss", recording()), ("2 % loss", run)))


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_writes_a_video_for_the_browser(tmp_path, monkeypatch):
    monkeypatch.setattr(clip, "SECONDS", 2)
    path = tmp_path / "clip.mp4"
    write_clip(path, ("no loss", recording(*smooth())), ("2 % loss", recording(*smooth((3, 4)))))
    assert [p.name for p in tmp_path.iterdir()] == ["clip.mp4"]
    ask = ["ffprobe", "-v", "error", "-of", "csv=p=0"]
    ask += ["-show_entries", "stream=codec_name,pix_fmt,nb_frames", str(path)]
    done = subprocess.run(ask, capture_output=True, text=True, check=True)
    assert done.stdout.strip() == f"h264,yuv420p,{5 * FPS}"  # the pause and 2 s around it


def test_ffmpeg_error_is_shown_and_leaves_no_file(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    program = tmp_path / "bin" / "ffmpeg"
    program.write_text("#!/bin/sh\necho no such encoder >&2\nexit 1\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"), prepend=":")
    side = "", recording(0, 1)
    with pytest.raises(RuntimeError, match="no such encoder"):
        write_clip(tmp_path / "clip.mp4", side, side)
    assert [p.name for p in tmp_path.iterdir()] == ["bin"]


def test_test_has_its_answer_without_ffmpeg(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    save_clip(tmp_path, dict.fromkeys([CLEAN.name, *PAUSE_REPEATS], recording(0, 1)))
    assert "WARNING: the report will have no clip" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())
