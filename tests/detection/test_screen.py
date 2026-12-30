import json
import re
from pathlib import Path

import cv2
import numpy as np
import pytest

from sim.testcard import VIEW_TOP, draw_corner_tags
from stand.detection import coco, screen

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware/testcard/src"
FINE = 8  # the drawn screen is enlarged: its edges get into the frame between the pixels


def behind(points, size=(800, 800), move=(0, 0)):
    """Points of the frame → the screen, with the numbers of the real stand on 30 December 2026.

    In every mode a pixel of the camera is the same, a bigger frame only sees more around.
    """
    x, y = ((np.asarray(points, float) - move - np.array(size) / 2) / 400).T
    bulge = 183.6 * (1 + 0.0135 * (x**2 + y**2))
    side = 1 + 0.004 * x - 0.006 * y  # the camera does not look quite straight
    return np.stack([145 + (x - 0.01 * y) * bulge / side, 184 + (y + 0.01 * x) * bulge / side], 1)


def shot(size=(800, 800), move=(0, 0)):
    """The calibration screen as the camera sees it: lens, glow of white, blur, noise."""
    drawn = np.kron(np.rot90(draw_corner_tags(), -1), np.ones((FINE, FINE), np.uint8))
    drawn = cv2.dilate(drawn, np.ones((5, 5), np.uint8))  # white grows by a quarter of a pixel
    drawn = cv2.GaussianBlur(drawn, (0, 0), 0.5 * FINE)
    rows, columns = np.mgrid[0 : size[1], 0 : size[0]] + 0.5
    source = behind(np.stack([columns.ravel(), rows.ravel()], 1), size, move)
    source[:, 1] += VIEW_TOP
    source = (source * FINE - 0.5).reshape(size[1], size[0], 2).astype(np.float32)
    frame = cv2.remap(drawn, source, None, cv2.INTER_LINEAR, borderValue=0).astype(float)
    frame = 10 + frame * 0.9 + np.random.default_rng(1).normal(0, 3, frame.shape)
    return np.clip(frame, 0, 255).astype(np.uint8)


@pytest.fixture(scope="module")
def frame():
    return shot()


@pytest.mark.parametrize("size", [(800, 800), (1280, 960)])
def test_finds_every_point_of_the_screen(size):
    place = screen.find(shot(size))
    across, down = np.meshgrid(np.linspace(0, 320, 9), np.linspace(0, 368, 9))
    points = np.stack([across.ravel(), down.ravel()], 1)
    apart = np.hypot(*(behind(place.to_frame(points), size) - points).T)
    assert apart.max() < 0.25  # pixels of the screen
    assert place.scale == pytest.approx(400 / 183.6, rel=0.01)


@pytest.mark.parametrize("move", [(0, 0), (1.5, 0), (0, -1.2), (2.5, -3)])
def test_measures_how_far_the_screen_moved(frame, move):
    before, after = screen.find(frame), screen.find(shot(move=move))
    expected = np.hypot(*move)
    assert screen.shift(before, after) == pytest.approx(expected, abs=0.15)
    if expected < screen.MAX_SHIFT_PX:
        assert screen.check_still(before, after) == screen.shift(before, after)
    else:
        with pytest.raises(RuntimeError, match=r"moved by 3\.\d px .* the limit is 2"):
            screen.check_still(before, after)


def test_another_camera_mode_is_not_a_shift(frame):
    with pytest.raises(RuntimeError, match="800×800 and became 1280×960"):
        screen.shift(screen.find(frame), screen.find(shot((1280, 960))))


def test_says_which_tag_is_not_visible(frame):
    covered = frame.copy()
    covered[:200, 500:] = 255
    with pytest.raises(RuntimeError, match=r"does not see the calibration tags: top right$"):
        screen.find(covered)


def test_picture_must_be_upright(frame):
    with pytest.raises(RuntimeError, match="not upright"):
        screen.find(frame[::-1, ::-1])
    with pytest.raises(RuntimeError, match="top left, top right, bottom right, bottom left"):
        screen.find(np.ascontiguousarray(frame[:, ::-1]))  # a mirrored tag is not a tag


def test_tag_in_a_wrong_place_is_noticed(frame):
    wrong = frame.copy()
    wrong[600:770, 590:750] = frame[600:770, 580:740]
    with pytest.raises(RuntimeError, match="from where they should be"):
        screen.find(wrong)


def test_picture_stands_where_the_firmware_draws_it(frame):
    place = screen.find(frame)
    # drawJpeg: rows (368 − 213) / 2 = 77, columns (320 − 319) / 2 = 0 counted from the other side
    assert np.allclose(place.picture(319, 213, [(0, 0)]), place.to_frame([(1, 77)]))
    assert np.allclose(place.picture(319, 213)[2], place.to_frame([(320, 290)]))
    assert np.allclose(place.picture(276, 368, [(10, 20)]), place.to_frame([(32, 20)]))


def test_way_back_from_the_frame(frame):
    place = screen.find(frame)
    points = np.array([(0, 0), (320, 0), (17.5, 340), (160, 184), (320, 368)], float)
    assert np.allclose(place.to_screen(place.to_frame(points)), points, atol=1e-4)
    in_frame = place.picture(276, 368, [(10, 20)])
    assert np.allclose(place.to_picture(276, 368, in_frame), [(10, 20)], atol=1e-4)


def test_shows_the_tags_before_it_looks(frame, monkeypatch):
    calls, picture = [], "tags"

    def request(url, method="GET", body=None):
        calls.append((method, url))
        if url == "http://camera/capture":
            return cv2.imencode(".jpg", frame)[1].tobytes()
        return json.dumps({"picture": picture}).encode()

    monkeypatch.setattr(coco, "request", request)
    monkeypatch.setattr(screen, "SETTLE_S", 0)
    assert screen.look("http://camera", "http://testcard").error < 0.5
    assert calls == [
        ("POST", "http://testcard/api/screen?name=tags"),
        ("GET", "http://camera/capture"),
    ]
    picture = None  # 202: the command is accepted, but another screen is still open
    with pytest.raises(RuntimeError, match="the TestCard is busy"):
        screen.look("http://camera", "http://testcard")


def test_sizes_match_firmware():
    code = (FIRMWARE / "main.cpp").read_text(encoding="utf-8")

    def number(name):
        return int(re.search(rf"\b{name} = (\d+)", code)[1])

    assert (number("CORNER_CELL"), number("CORNER_MARGIN")) == (screen.CELL, screen.MARGIN)
    assert (number("VIEW_TOP"), number("VIEW_H")) == (VIEW_TOP, coco.VIEW[1])
    app = (FIRMWARE / "app.h").read_text(encoding="utf-8")
    assert f'"{screen.SCREEN}"' in re.search(r"PICTURES\[\] = \{(.*?)\}", app, re.S)[1]


def test_page_draws_the_same_tags_as_firmware():
    codes = (FIRMWARE / "tag36h11.h").read_text(encoding="utf-8").split("TAG_CODES[TAG_COUNT]")[1]
    page = (FIRMWARE / "www/index.html").read_text(encoding="utf-8")
    drawn = re.search(r"\n  tags\(\) \{(.*?)\n  \}", page, re.S)[1]
    assert re.findall(r"'([0-9a-f]{9})'", drawn) == re.findall(r"0x([0-9a-f]{9})", codes)[:4]
    corners = re.findall(r"', (\d+), (\d+)\]", drawn)
    starts = screen.PLACES.min(axis=1).astype(int)
    assert corners == [(str(y), str(320 - x - screen.SIDE)) for x, y in starts]
