"""Changed pictures: the picture itself, the way back for the boxes, mistakes in the yaml."""

import numpy as np
import pytest

from stand.detection import changes
from stand.detection.changes import Change

LIGHT = Change("dark", "less_light", {"light": 0.0625, "noise": 4})
MIRROR = Change("mirror", "mirror")
SHIFT = Change("shift", "shift", {"pixels": 10})
WIDE, TALL, SQUARE, ALMOST = (213, 320, 3), (368, 245, 3), (320, 320, 3), (308, 320, 3)


def noise(shape):
    return np.random.default_rng(0).integers(0, 256, shape, np.uint8)


def test_less_light():
    grey = np.full(WIDE, 200, np.uint8)
    half = changes.less_light(grey, 1, 0.5, 1e-9)
    assert (half == 146).all()  # sRGB: half of the light is not half of the number
    dark = LIGHT.apply(grey, 1)
    # 200 is 0.578 of the full light, a sixteenth of it is 0.036, and that is 53.4 in the picture.
    assert dark.mean() == pytest.approx(53.4, abs=0.1) and dark.std() == pytest.approx(4, abs=0.1)


def test_dark_picture_is_the_same_every_time():
    image = noise(WIDE)
    np.testing.assert_array_equal(LIGHT.apply(image, 7), LIGHT.apply(image, 7))
    assert (LIGHT.apply(image, 7) != LIGHT.apply(image, 8)).any()


def test_motion_blur_is_only_sideways():
    image = np.zeros(WIDE, np.uint8)
    image[100, 100] = 90
    after = Change("blur", "motion_blur", {"pixels": 9}).apply(image, 1)
    assert (after[100, 96:105] == 10).all()
    assert after.sum() == image.sum()


def test_compression_keeps_the_colours_in_their_places():
    image = np.zeros(WIDE, np.uint8)
    image[..., 0] = 200  # red
    after = Change("jpeg", "compression", {"quality": 20}).apply(image, 1)
    assert after.shape == image.shape
    assert after[..., 0].mean() > 180 and after[..., 2].mean() < 20


def test_brightness_does_not_overflow():
    image = np.array([[[10, 100, 250]]], np.uint8)
    assert changes.brightness(image, 1, 1.2).tolist() == [[[12, 120, 255]]]


@pytest.mark.parametrize("shape", [WIDE, TALL, SQUARE, ALMOST])
@pytest.mark.parametrize("change", [MIRROR, SHIFT])
def test_box_comes_back_to_the_same_pixels(change, shape):
    """Cuts a box out of the changed picture, and the same one out of the usual picture."""
    image = noise(shape)
    height, width = shape[:2]
    changed = change.apply(image, 1)
    box = (150, 100, 190, 180)
    left, top, right, bottom = change.back(box, width, height)
    there = changed[box[1] : box[3] + 1, box[0] : box[2] + 1]
    here = image[top : bottom + 1, left : right + 1]
    np.testing.assert_array_equal(there[:, ::-1] if change is MIRROR else there, here)


@pytest.mark.parametrize(
    ("shape", "place"),
    [(WIDE, (0, 63)), (TALL, (71, 0)), (SQUARE, (0, 0)), (ALMOST, (0, 12))],
)
def test_shift_loses_nothing(shape, place):
    """By 10 px from the middle. ALMOST has a margin of 6, so it is moved only by 6."""
    image = noise(shape)
    changed = SHIFT.apply(image, 1)
    left, top = place
    assert changed.shape == (max(shape), max(shape), 3)
    np.testing.assert_array_equal(
        changed[top : top + shape[0], left : left + shape[1]],
        image,
    )
    assert SHIFT.back((left, top, left + 5, top + 5), shape[1], shape[0]) == (0, 0, 5, 5)


def test_box_on_the_grey_part_is_cut():
    assert SHIFT.back((0, 0, 319, 319), 320, 213) == (0, 0, 319, 212)


def test_other_changes_leave_the_box():
    assert LIGHT.back((1, 2, 3, 4), 320, 213) == (1, 2, 3, 4)


def test_plan_in_the_repository():
    plan = changes.read()
    assert plan.dataset == "offline-v1"
    assert [c.name for c in plan.conditions] == ["dark", "blur", "jpeg"]
    assert [c.name for c, _ in plan.metamorphic] == ["mirror", "darker", "brighter", "shift"]
    image = noise(WIDE)
    for change in [*plan.conditions, *(c for c, _ in plan.metamorphic)]:
        after = change.apply(image, 1)
        assert after.dtype == np.uint8 and after.shape[2] == 3, change.name


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("change: mirror", "change: mirrored", "mirror: change must be one of"),
        ("quality: 20", "level: 20", "jpeg: compression takes exactly: quality"),
        ("quality: 20", "quality: -20", "jpeg: quality must be a number above 0"),
        ("small_below: 16", "small_below: 60", "small objects must be smaller"),
        ("sure: 0.5", "sure: 50", "sure must be between 0 and 1"),
        ("max_lost_pct: 4", "max_lost: 4", "mirror: max_lost_pct must be between"),
        ("dataset: offline-v1", "dataset: offline-v7", "no set offline-v7"),
        ("dataset: offline-v1", "", "expected exactly"),
    ],
)
def test_mistake_in_the_plan_is_refused(old, new, message, tmp_path):
    text = changes.LIST.read_text()
    assert old in text
    path = tmp_path / "conditions.yaml"
    path.write_text(text.replace(old, new, 1))
    with pytest.raises(RuntimeError, match=message):
        changes.read(path)
