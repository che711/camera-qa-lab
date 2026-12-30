"""The ML model on the camera, on hardware: it runs, counts right and finds an object.

The pictures go to the camera over the network, its lens is not used. How well the model finds
objects is measured apart, on many pictures: ``stand.detection.chip``.
"""

from __future__ import annotations

import allure
import cv2
import numpy as np
import pytest

from stand.detection import metrics, model
from stand.video.camera import UPLOAD_TIMEOUT_S, Camera, detect_path
from stand.video.report import step

pytestmark = allure.feature("ML model")

SIGN = (92, 23, 229, 160)  # where the model on the computer sees it, certainty 0.95


def stop_sign() -> np.ndarray:
    """A picture that belongs to nobody and needs no download, RGB, 320×240."""
    image = np.full((240, 320, 3), (150, 180, 210), np.uint8)
    image[170:] = (90, 110, 80)
    cv2.rectangle(image, (156, 150), (164, 239), (120, 120, 120), -1)
    angles = np.pi / 8 + np.arange(8) * np.pi / 4
    for radius, color in ((74, (255, 255, 255)), (68, (190, 20, 30))):
        corners = np.stack([160 + radius * np.cos(angles), 92 + radius * np.sin(angles)], axis=1)
        cv2.fillPoly(image, [corners.round().astype(np.int32)], color)
    white, font = (255, 255, 255), cv2.FONT_HERSHEY_SIMPLEX
    cv2.putText(image, "STOP", (107, 106), font, 1.25, white, 5)
    return image


@pytest.fixture
@allure.title("The camera runs a model that finds objects")
def detector(camera: Camera) -> Camera:
    now = camera.models()
    if now["active"] is None:
        pytest.skip("the camera has no active model: upload one first, see README.md")
    assert now["running"], f"the active model does not run: {now['problem']}"
    assert now["running"]["detector"], "the active model does not find objects"
    return camera


@allure.title("The model on the camera is the one from models.yaml, and it counts right")
def test_active_model(detector: Camera) -> None:
    expected = model.read()[model.CURRENT].chip
    assert expected
    now = detector.models()
    with step("the file is the same"):
        assert now["slots"][now["active"]]["sha256"] == expected.sha256
    with step("the answer to the test picture is the reference, number for number"):
        assert now["running"]["answer"] == expected.answer
    with step("the camera compares it by itself at every start"):
        assert now["running"]["self_test"] is True, "upload the model again, with its answer"


@allure.title("The camera finds a stop sign, and twice in the same way")
def test_finds_an_object(detector: Camera) -> None:
    image = stop_sign()
    height, width = image.shape[:2]
    path = detect_path(width, height)
    answers = [detector.call(path, image.tobytes()) for _ in range(2)]
    with step("one stop sign in its place"):
        assert [code for code, _ in answers] == [200, 200]
        [found] = answers[0][1]["detections"]
        assert found["class"] == "stop sign"
        assert found["score"] > 0.5
        assert metrics.iou(tuple(found["box"]), SIGN) > 0.8
    with step("the second answer is the same"):
        assert answers[1][1]["detections"] == answers[0][1]["detections"]
    with step("the time of every step is there"):
        assert all(answers[0][1]["ms"][stage] > 0 for stage in ("pre", "infer", "post"))


@allure.title("An object that is just over the certainty limit is not lost")
def test_uncertain_object(detector: Camera) -> None:
    # The same sign, almost grey: 4 % of the contrast is left. The model gives it a score of 0.27,
    # and the limit is 0.25. Firmware 1.5.0 rounded the limit up and found nothing here.
    image = np.rint(128 + (stop_sign().astype(float) - 128) * 0.04).astype(np.uint8)
    height, width = image.shape[:2]
    code, answer = detector.call(detect_path(width, height), image.tobytes())
    with step(f"answer: {code}, {answer.get('detections')}"):
        assert code == 200
        [found] = answer["detections"]
        assert found["class"] == "stop sign"
        assert 0.25 < found["score"] < 0.3


@allure.title("Refuses {what}")
@pytest.mark.parametrize(
    ("what", "path", "size"),
    [
        ("a picture without its size", "/api/detect/image", 320 * 240 * 3),
        ("a picture shorter than its size", detect_path(320, 240), 320 * 240 * 3 - 1),
        ("a picture longer than its size", detect_path(320, 240), 320 * 240 * 3 + 1),
        ("a picture 16 pixels wide", detect_path(16, 240), 16 * 240 * 3),
        ("a picture 1921 pixels wide", detect_path(1921, 32), 1921 * 32 * 3),
        ("a picture of 1920×1088", detect_path(1920, 1088), 1920 * 1088 * 3),
    ],
)
def test_refuses_picture(detector: Camera, what: str, path: str, size: int) -> None:
    uptime_s = detector.status()["uptime_s"]
    # The biggest picture is 6 MB. Right after a restart the camera takes it for up to 20 s.
    code, answer = detector.call(path, bytes(size), timeout=UPLOAD_TIMEOUT_S)
    with step(f"answer: {code}, {answer}"):
        assert code == 400
    with step("the camera did not restart"):
        assert detector.status()["uptime_s"] >= uptime_s
