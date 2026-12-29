"""Camera settings on hardware: every one changes the picture, a wrong value changes nothing."""

from __future__ import annotations

import time
from typing import Any

import allure
import cv2
import numpy as np
import pytest

from stand.video.camera import SETTLE_S, Camera
from stand.video.report import step

pytestmark = allure.feature("Camera settings")

START = {"mode": {"width": 800, "height": 800, "fps": 50}, "quality": 90}
WRONG = {
    "quality 0": {"quality": 0},
    "quality 101": {"quality": 101},
    "quality 296, in one byte it turns into 40": {"quality": 296},
    "a mode that does not exist": {"mode": {"width": 801, "height": 800}},
    "width 66336, in two bytes it turns into 800": {"mode": {"width": 66336, "height": 800}},
    "a mode without height": {"mode": {"width": 800}},
    "contrast 256": {"contrast": 256},
    "contrast 65636, in two bytes it turns into 100": {"contrast": 65636},
    "not JSON": b"{oops",
}


def thumbnail(camera: Camera) -> np.ndarray:
    gray = cv2.cvtColor(camera.picture(), cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA).astype(float)
    if small.std() < 10:
        raise RuntimeError("the picture is blank: does the camera see the TestCard?")
    return small


def how_turned(before: np.ndarray, after: np.ndarray) -> str:
    """Which setting turned the picture; it is judged by the frames, not by what the camera says."""
    expected = {"vflip": np.flipud(before), "hmirror": np.fliplr(before), "nothing": before}
    likeness = {
        name: round(float(np.corrcoef(picture.ravel(), after.ravel())[0, 1]), 2)
        for name, picture in expected.items()
    }
    with step(f"likeness to the old picture, turned by each setting: {likeness}"):
        return max(likeness, key=likeness.__getitem__)


def colorfulness(camera: Camera) -> float:
    """0 is a gray picture."""
    picture = camera.picture().astype(int)
    return float((picture.max(axis=2) - picture.min(axis=2)).mean())


@allure.title("Every mode gives a picture of its size")
def test_modes(camera: Camera) -> None:
    modes = camera.call("/api/settings")[1]["modes"]
    assert modes
    for mode in modes:
        size = mode["width"], mode["height"]
        with step(f"{size[0]}×{size[1]}"):
            camera.change({"mode": mode})
            assert camera.picture_size() == size


@allure.title("Lower JPEG quality gives a smaller file")
def test_quality(camera: Camera, testcard_on: None) -> None:
    camera.change({"quality": 90})
    fine = len(camera.jpeg())
    camera.change({"quality": 20})
    coarse = len(camera.jpeg())
    with step(f"quality 90: {fine // 1000} KB, quality 20: {coarse // 1000} KB"):
        assert coarse < fine / 2


@allure.title("{name} turns the picture")
@pytest.mark.parametrize("name", ["vflip", "hmirror"])
def test_flips(camera: Camera, testcard_on: None, name: str) -> None:
    before = thumbnail(camera)
    camera.change({name: not camera.settings()[name]})
    assert how_turned(before, thumbnail(camera)) == name


@allure.title("Saturation 0 gives a gray picture")
def test_saturation(camera: Camera, testcard_on: None) -> None:
    # In the measuring mode the camera only remembers the four controls and does not apply them.
    camera.change({"fixed_color": False, "saturation": 255})
    bright = colorfulness(camera)
    camera.change({"saturation": 0})
    gray = colorfulness(camera)
    with step(f"colorfulness at 255: {bright:.1f}, at 0: {gray:.1f}"):
        assert gray < bright / 4


@allure.title("Refuses {what}")
@pytest.mark.parametrize("what", WRONG)
def test_wrong_values(camera: Camera, what: str) -> None:
    wrong: dict[str, Any] | bytes = WRONG[what]
    camera.change(START)
    before = camera.settings()
    code, answer = camera.call("/api/settings", wrong)
    with step(f"refused: {code}, {answer.get('error')}"):
        assert code == 400, f"the camera took {wrong!r} and set {camera.settings()}"
        assert answer["error"]
    with step("the settings are the same"):
        assert camera.settings() == before


@allure.title("A request with one wrong value is not applied in part")
def test_partly_wrong_request(camera: Camera, testcard_on: None) -> None:
    camera.change(START)
    before, picture = camera.settings(), thumbnail(camera)
    code, _ = camera.call("/api/settings", {"vflip": not before["vflip"], "contrast": 256})
    assert code == 400
    with step("the settings are the same"):
        assert camera.settings() == before
    time.sleep(SETTLE_S)
    assert how_turned(picture, thumbnail(camera)) == "nothing", "refused, but the picture turned"
