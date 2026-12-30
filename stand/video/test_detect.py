"""The ML model on the camera, on hardware: it runs, counts right and finds an object.

Most of the pictures go to the camera over the network, its lens is not used. How well the model
finds objects is measured apart, on many pictures: ``stand.detection.chip`` and
``stand.detection.camera``.
"""

from __future__ import annotations

import json
import time
from itertools import pairwise

import allure
import cv2
import numpy as np
import pytest

from stand.detection import metrics, model
from stand.detection.camera import Part, rgb
from stand.video.camera import UPLOAD_TIMEOUT_S, Camera, detect_path
from stand.video.report import step
from stand.video.viewer.mjpeg import Recorder

pytestmark = allure.feature("ML model")

SIGN = (92, 23, 229, 160)  # where the model on the computer sees it, certainty 0.95
CAPTURE = "/api/detect/capture"
MAX_PAUSE_S = 1.0  # in the video while the model runs; usually 0.1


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


@allure.title("The model sees the same frame that the camera gives to the computer")
def test_frame_of_the_model(detector: Camera, testcard_on: None) -> None:
    part = Part(150, 250, 500, 300)
    head, _, numbers = detector.data(f"{CAPTURE}?{part.query}&raw=1", b"").partition(b"\n")
    facts = json.loads(head)
    frame = detector.data(f"/api/detect/frame?id={facts['frame_id']}")
    with step("there is a picture in the frame"):
        cut = part.of(rgb(frame, facts["width"], facts["height"]))
        assert cut.std() > 10, "does the camera see the TestCard?"
    # The computer cuts the same part out and sends it back as an ordinary picture.
    path = f"{detect_path(part.w, part.h)}&raw=1"
    head, _, expected = detector.data(path, cut.tobytes()).partition(b"\n")
    with step("the raw numbers of the model are the same, one for one"):
        assert numbers == expected
    with step("the boxes are the same, but counted from the corner of the whole frame"):
        shift = (part.x, part.y, part.x, part.y)
        boxes = [np.add(d["box"], shift).tolist() for d in json.loads(head)["detections"]]
        assert [d["box"] for d in facts["detections"]] == boxes


@allure.title("Only the last frame is kept, and every request takes a new one")
def test_last_frame(detector: Camera) -> None:
    first, second = (detector.call(CAPTURE, b"")[1] for _ in range(2))
    with step("the second frame is later than the first one"):
        assert second["frame_id"] > first["frame_id"]
        assert second["camera_us"] > first["camera_us"]
    with step("the model got the whole frame, nothing else was asked for"):
        assert second["part"] == [0, 0, second["width"], second["height"]]
    with step("the first frame is gone"):
        assert detector.call(f"/api/detect/frame?id={first['frame_id']}")[0] == 404
    with step("the second one is there, whole"):
        frame = detector.data(f"/api/detect/frame?id={second['frame_id']}")
        assert len(frame) == second["width"] * second["height"] * 2


@allure.title("Refuses {what}")
@pytest.mark.parametrize(
    ("what", "query"),
    [
        ("a part without its height", "x=0&y=0&w=300"),
        ("a part that sticks out to the right", "x=501&y=0&w=300&h=300"),
        ("a part that sticks out at the bottom", "x=0&y=501&w=300&h=300"),
        ("a part that begins outside", "x=-1&y=0&w=300&h=300"),
        ("a part 16 pixels wide", "x=0&y=0&w=16&h=300"),
    ],
)
def test_refuses_part(detector: Camera, what: str, query: str) -> None:
    detector.change({"mode": {"width": 800, "height": 800, "fps": 50}})
    code, answer = detector.call(f"{CAPTURE}?{query}", b"")
    with step(f"answer: {code}, {answer}"):
        assert code == 400


@allure.title("The video and the API go on while the model runs")
def test_video_goes_on(detector: Camera) -> None:
    with Recorder(detector.url) as recorder:
        time.sleep(1)
        start = time.time_ns() // 1000
        for _ in range(3):
            assert detector.call(CAPTURE, b"")[0] == 200
            detector.status()
        end = time.time_ns() // 1000
    during = [f.arrived_us for f in recorder.frames if start <= f.arrived_us <= end]
    pauses = [(b - a) / 1e6 for a, b in pairwise([start, *during, end])]
    with step(f"{len(during)} frames in {(end - start) / 1e6:.1f} s, pause {max(pauses):.2f} s"):
        assert recorder.breaks == 0
        assert max(pauses) < MAX_PAUSE_S
