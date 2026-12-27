import re
from pathlib import Path

import numpy as np
import pytest

from sim import testcard
from sim.source import FPS, shown_frame
from sim.testcard import draw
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


def test_dot_goes_clockwise_once_a_second():
    def dot(frame: int) -> tuple[float, float]:
        ys, xs = np.nonzero(draw(frame)[:, 300:] == 0)
        return xs.mean() + 300, ys.mean()

    top, right, bottom, left = (dot(frame) for frame in (0, 5, 10, 15))
    assert top == pytest.approx((390, 160 - 73), abs=1)
    assert right == pytest.approx((390 + 73, 160), abs=1)
    assert bottom == pytest.approx((390, 160 + 73), abs=1)
    assert left == pytest.approx((390 - 73, 160), abs=1)
    assert dot(20) == top


def test_every_number_gets_into_the_video():
    shown = [shown_frame(i) for i in range(10 * FPS + 1)]
    assert sorted(set(shown)) == list(range(201))  # 10 s with 20 numbers each
    assert shown == sorted(shown)
