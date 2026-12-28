import re
from pathlib import Path

import cv2
import numpy as np
import pytest

from stand.video.analyze import tags
from stand.video.analyze.tags import TAG_COUNT, match_cells, read_jpeg, read_tag, tag_cells

ROOT = Path(__file__).resolve().parents[2]
CELL = 28  # as on the 480 × 320 TestCard screen; the tag square here is from (48, 48) to (272, 272)


def screen(cells: np.ndarray) -> np.ndarray:
    """The TestCard screen with a tag; cells from 0 (black) to 1 (white)."""
    image = np.full((320, 480), 255, np.uint8)
    image[48:272, 48:272] = 0
    data = np.kron(cells, np.ones((CELL, CELL)))
    image[48 + CELL : 272 - CELL, 48 + CELL : 272 - CELL] = np.round(data * 255)
    return image


def shot(cells: np.ndarray, turns: int = 0) -> np.ndarray:
    """The same screen as the camera sees it: perspective, dark background, blur, noise, JPEG."""
    source = np.float32([[0, 0], [480, 0], [480, 320], [0, 320]])
    target = np.float32([[90, 160], [700, 140], [715, 560], [80, 545]])
    m = cv2.getPerspectiveTransform(source, target)
    image = cv2.warpPerspective(screen(cells), m, (800, 700), borderValue=25)
    image = cv2.GaussianBlur(np.rot90(image, turns), (0, 0), 1.5).astype(np.float64)
    image = 20 + image * 0.8 + np.random.default_rng(7).normal(0, 6, image.shape)
    ok, jpeg = cv2.imencode(".jpg", np.clip(image, 0, 255).astype(np.uint8))
    assert ok
    return cv2.imdecode(jpeg, cv2.IMREAD_COLOR)


def mix(first: int, share: float) -> np.ndarray:
    cells = tag_cells().astype(float)
    return cells[first] * (1 - share) + cells[(first + 1) % TAG_COUNT] * share


@pytest.mark.parametrize("tag", [0, 1, 68, 293, 500, 586])
@pytest.mark.parametrize("turns", range(4))
def test_reads_single_tag_in_any_rotation(tag, turns):
    reading = read_tag(shot(mix(tag, 0), turns))
    assert reading is not None
    assert reading.tag == tag
    assert not reading.mixed


def test_every_tag_matches_itself():
    assert [match_cells(cells.astype(float)).tag for cells in tag_cells()] == list(range(TAG_COUNT))


@pytest.mark.parametrize("first", [5, 300, 586])  # 0 comes after 586
@pytest.mark.parametrize("share", [0.2, 0.4, 0.6, 0.8])
def test_reads_two_neighbour_tags(first, share):
    reading = read_tag(shot(mix(first, share)))
    assert reading is not None
    assert reading.first == first
    assert reading.mixed
    assert reading.share == pytest.approx(share, abs=0.07)
    assert reading.tag == (first if share < 0.5 else (first + 1) % TAG_COUNT)


def test_reads_tags_split_by_draw_order():
    # The TestCard has already redrawn the first 18 cells, the rest are still almost as before.
    share = np.where(tags._DRAW_ORDER < 18, 0.9, 0.3)
    reading = read_tag(shot(mix(100, 0) * (1 - share) + mix(101, 0) * share))
    assert reading is not None
    assert reading.first == 100


def test_reads_real_frame_with_two_tags():
    # A frame from the P4 camera; the numbers match the TestCard log. OpenCV's detector fails on it.
    reading = read_jpeg((ROOT / "tests/video/data/two_tags_68_69.jpg").read_bytes())
    assert reading is not None
    assert reading.first == 68
    assert reading.mixed


def test_no_reading_without_a_tag():
    rng = np.random.default_rng(3)
    assert read_tag(np.full((480, 640, 3), 200, np.uint8)) is None
    assert read_tag(rng.integers(0, 256, (480, 640), np.uint8)) is None
    assert read_jpeg(b"not a jpeg") is None
    assert all(match_cells(rng.random((6, 6))) is None for _ in range(50))


def test_no_reading_when_tag_is_cut_off():
    image = shot(mix(42, 0))
    assert read_tag(image) is not None
    assert read_tag(image[:, 220:]) is None


def test_codes_and_draw_order_match_firmware():
    header = (ROOT / "firmware/testcard/src/tag36h11.h").read_text(encoding="utf-8")

    def numbers(name: str) -> list[int]:
        body = re.search(rf"{name}\[[^\]]*\]\s*=\s*\{{([^}}]*)\}}", header)[1]
        return [int(n, 0) for n in re.findall(r"0x[0-9a-f]+|\d+", body)]

    codes, xs, ys = numbers("TAG_CODES"), numbers("TAG_BIT_X"), numbers("TAG_BIT_Y")
    assert (len(codes), len(xs), len(ys)) == (TAG_COUNT, 36, 36)
    drawn = np.zeros((TAG_COUNT, 6, 6), bool)
    order = np.zeros((6, 6), int)
    for i, (x, y) in enumerate(zip(xs, ys, strict=True)):
        row, col = y - min(ys), x - min(xs)
        order[row, col] = i
        drawn[:, row, col] = [code >> (35 - i) & 1 for code in codes]
    # The firmware draws the tag rotated 180° relative to OpenCV.
    assert np.array_equal(np.rot90(drawn, 2, axes=(1, 2)), tag_cells())
    assert np.array_equal(np.rot90(order, 2), tags._DRAW_ORDER)
