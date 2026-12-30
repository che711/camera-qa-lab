"""The model on the camera, checked without a camera."""

import io
import json
from http.client import IncompleteRead
from types import SimpleNamespace

import numpy as np
import pytest
from test_detector import DOG, raw

from stand.detection import chip, detector, run
from stand.detection.detector import Detection

STEPS = {"box0": -2, "score0": -2, "box1": -3, "score1": -1, "box2": -3, "score2": -1}


def answer_of_the_camera(image, outputs, detections=(), change=None):
    """What the camera sends for a picture if its model gives these outputs."""
    height, width = image.shape[:2]
    square = detector.fit(image, detector.place(width, height))
    arrays = {"input": (np.rint(square / 255 * 128)[None], -7)}
    for name, array in zip(detector.OUTPUTS, outputs, strict=True):
        arrays[name] = (np.rint(array.transpose(0, 2, 3, 1) / 2.0 ** STEPS[name]), STEPS[name])
    if change:
        change(arrays)
    head = {
        "model_sha256": "0" * 64,
        "ms": {"pre": 6.1, "infer": 467.0, "post": 5.5},
        "detections": [{"class": d.name, "score": d.score, "box": d.box} for d in detections],
        "tensors": [
            {"name": name, "shape": array.shape, "exponent": exponent}
            for name, (array, exponent) in arrays.items()
        ],
    }
    numbers = [array.clip(-128, 127).astype(np.int8).tobytes() for array, _ in arrays.values()]
    return json.dumps(head).encode() + b"\n" + b"".join(numbers)


@pytest.fixture
def pictures(monkeypatch):
    """One picture, and a computer whose model sees a dog in it."""
    image = np.random.default_rng(1).integers(0, 256, (240, 320, 3), np.uint8)
    outputs = raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))
    monkeypatch.setattr(run, "shown", lambda path: image)

    class Computer:
        def raw(self, square):
            return outputs

        def __call__(self, image):
            return [Detection("dog", 0.8, (56, 64, 136, 112))]

    return SimpleNamespace(image=image, outputs=outputs, computer=Computer())


def compared(pictures, monkeypatch, **options):
    body = answer_of_the_camera(pictures.image, pictures.outputs, **options)
    monkeypatch.setattr(chip, "ask", lambda *args, **kwargs: chip.parse(body))
    return chip.compare("http://camera", pictures.computer, {7: None}, cores=1)


def test_numbers_of_the_chip():
    image = np.zeros((240, 320, 3), np.uint8)
    answer = chip.parse(answer_of_the_camera(image, raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))))
    assert answer.ms["infer"] == 467.0
    score = answer.tensors["score1"]
    assert (score.step, score.numbers.shape) == (0.5, (1, 80, 20, 20))
    assert score.values[0, DOG, 7, 5] == 1.5  # 1.39 without rounding


def test_cut_answer_is_an_error():
    body = answer_of_the_camera(np.zeros((240, 320, 3), np.uint8), raw())
    with pytest.raises((RuntimeError, ValueError)):
        chip.parse(body[:-1])
    with pytest.raises(RuntimeError, match="bytes of raw numbers"):
        chip.parse(body + b"\0")


@pytest.mark.parametrize(("number", "found"), [(-1.0, 0), (-0.5, 1)])
def test_limit_of_the_chip_is_rounded(number, found):
    # The limit of 0.25 is −1.10 for a raw number. The chip rounds it to a step of 0.5, to −1.0, and
    # the number must be higher. So −1.0, a score of 0.27, is lost, though 0.27 is over 0.25.
    image = np.zeros((240, 320, 3), np.uint8)
    outputs = raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))
    outputs[3][0, DOG, 7, 5] = number
    answer = chip.parse(answer_of_the_camera(image, outputs))
    assert len(chip.boxes_of_numbers(answer, 320, 240)) == found


def test_equal_models(pictures, monkeypatch):
    numbers = chip.parse(answer_of_the_camera(pictures.image, pictures.outputs))
    [dog] = chip.boxes_of_numbers(numbers, 320, 240)
    [line], result = compared(pictures, monkeypatch, detections=[dog])
    assert [d["class"] for d in line["detections"]] == ["dog"]
    assert result["pictures_with_other_input"] == result["pictures_with_other_boxes"] == []
    found = result["boxes"]
    assert (found["both"], found["only_chip"], found["only_computer"]) == (1, 0, 0)
    assert found["score_change"] == pytest.approx(0.0176, abs=1e-4)  # 1.39 became 1.5
    assert result["outputs"]["score1"]["within_a_step_pct"] == 100
    assert "1 found by both" in chip.table(result, 1)


def test_other_input_is_noticed(pictures, monkeypatch):
    def one_pixel(arrays):
        arrays["input"][0][0, 100, 100, 0] += 1 if arrays["input"][0][0, 100, 100, 0] < 100 else -1

    assert compared(pictures, monkeypatch, change=one_pixel)[1]["pictures_with_other_input"] == [7]


def test_other_program_is_noticed(pictures, monkeypatch):
    # The numbers are right, but the box that the camera made of them is wider.
    wider = Detection("dog", 0.817574, (56, 64, 140, 112))
    result = compared(pictures, monkeypatch, detections=[wider])[1]
    assert result["pictures_with_other_boxes"] == [7]


def test_lost_connection_is_not_the_end(pictures, monkeypatch):
    body = answer_of_the_camera(pictures.image, pictures.outputs)
    replies = [TimeoutError("timed out"), IncompleteRead(b""), chip.parse(body)]
    pauses = []

    def ask(*args, **kwargs):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(chip, "ask", ask)
    monkeypatch.setattr(chip.time, "sleep", pauses.append)
    lines, _ = chip.compare("http://camera", pictures.computer, {7: None}, cores=1)
    assert [line["id"] for line in lines] == [7]
    assert pauses == [chip.PAUSE_S] * 2


def test_camera_that_is_gone(pictures, monkeypatch):
    asked = []

    def ask(*args, **kwargs):
        asked.append(1)
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(chip, "ask", ask)
    monkeypatch.setattr(chip.time, "sleep", lambda seconds: None)
    with pytest.raises(ConnectionRefusedError):
        chip.compare("http://camera", pictures.computer, dict.fromkeys(range(100)), cores=1)
    assert (
        len(asked) == 2 * chip.ATTEMPTS
    )  # the first picture and the one ahead, not all the hundred


def test_refusal_is_not_repeated(pictures, monkeypatch):
    asked = []

    def ask(*args, **kwargs):
        asked.append(1)
        raise RuntimeError("the camera refused: 400")

    monkeypatch.setattr(chip, "ask", ask)
    with pytest.raises(RuntimeError, match="refused"):
        chip.compare("http://camera", pictures.computer, {7: None}, cores=1)
    assert len(asked) == 1


def test_camera_without_a_model(monkeypatch):
    now = {"active": 0, "running": None, "problem": "the camera crashed on this model"}
    body = io.BytesIO(json.dumps(now).encode())
    monkeypatch.setattr(chip.urllib.request, "urlopen", lambda *_, **__: body)
    with pytest.raises(RuntimeError, match="crashed on this model"):
        chip.running("http://camera")
