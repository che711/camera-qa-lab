import re
from pathlib import Path

import numpy as np
import pytest

from sim import testcard
from sim.source import FPS, shown_frame
from sim.testcard import clock, draw
from stand.video.analyze.tags import TAG_COUNT, read_tag

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware/testcard/src"


@pytest.mark.parametrize("frame", [0, 1, 199, 586, 587, 1000])
def test_screen_shows_tag_with_frame_number(frame):
    reading = read_tag(draw(frame))
    assert reading is not None
    assert reading.tag == frame % TAG_COUNT
    assert not reading.mixed


def test_tag_period_matches_firmware():
    pins = (FIRMWARE / "pins.h").read_text(encoding="utf-8")
    assert int(re.search(r"#define MEASURE_PERIOD_MS (\d+)", pins)[1]) == testcard.PERIOD_MS


@pytest.mark.parametrize(
    ("frame", "time"),
    [(0, "00:00:00.000"), (1, "00:00:00.050"), (1219, "00:01:00.950"), (73_220, "01:01:01.000")],
)
def test_clock_shows_the_time_of_the_frame(frame, time):
    assert clock(frame) == time


def test_time_stands_next_to_the_tag_and_leaves_its_margin_white():
    now, later = draw(0), draw(TAG_COUNT)  # the same tag at another time
    _, columns = np.nonzero(now != later)
    assert columns.min() > 356  # 328 is the edge of the tag, 28 more is its white margin
    assert columns.max() < 452  # the camera sees no further
    assert (now[:, 328:356] == 255).all()


def test_date_stands_below_the_time_inside_what_the_camera_sees():
    _, columns = np.nonzero(draw(0)[:, 409:] != 255)
    assert 409 + columns.min() >= 414
    assert 409 + columns.max() < 434


def test_every_number_gets_into_the_video():
    shown = [shown_frame(i) for i in range(10 * FPS + 1)]
    assert sorted(set(shown)) == list(range(201))  # 10 s with 20 numbers each
    assert shown == sorted(shown)
