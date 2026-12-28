import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from stand.detection import coco, detector, run, sets
from stand.detection.detector import Detection, Detector, Place, Settings

PERSON, CAR, CAT, DOG = (detector.NAMES.index(c) for c in ("person", "car", "cat", "dog"))


def raw(*boxes):
    """Raw numbers of the model: every box is (grid, column, row, class, certainty, four sides).

    The sides are left, top, right, bottom in cells of the grid.
    """
    out = []
    for size in (40, 20, 10):
        out += [np.zeros((1, 64, size, size), np.float32)]
        out += [np.full((1, 80, size, size), -20, np.float32)]
    for grid, x, y, c, certainty, *sides in boxes:
        out[2 * grid + 1][0, c, y, x] = np.log(certainty / (1 - certainty))
        for n, side in enumerate(sides):
            out[2 * grid][0, 16 * n + side, y, x] = 50
    return out


@pytest.fixture
def model(tmp_path, monkeypatch):
    """A model that always gives the numbers from ``answer`` and remembers its last input."""
    fake = SimpleNamespace(answer=raw(), given=None, path=tmp_path / "fake.onnx", outputs=None)
    fake.path.write_bytes(b"model")

    def node(name, shape):
        return SimpleNamespace(name=name, shape=shape)

    class Session:
        def __init__(self, *args, **kwargs):
            pass

        def get_inputs(self):
            return [node("images", [1, 3, 320, 320])]

        def get_outputs(self):
            names = fake.outputs or detector.OUTPUTS
            return [node(n, list(a.shape)) for n, a in zip(names, fake.answer, strict=True)]

        def run(self, names, inputs):
            assert names == list(detector.OUTPUTS)
            fake.given = inputs["images"]
            return fake.answer

    monkeypatch.setattr(detector.ort, "InferenceSession", Session)
    return fake


def test_numbers_of_the_classes():
    assert len(detector.NAMES) == 80
    assert (PERSON, CAR, CAT, DOG) == (0, 2, 15, 16)


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ((320, 240), Place(0, 40, 320, 240)),
        ((320, 213), Place(0, 53, 320, 213)),  # an odd margin: 53 above, 54 below
        ((276, 368), Place(40, 0, 239, 320)),  # 239.99998 in 32-bit numbers, the board cuts it too
        ((320, 320), Place(0, 0, 320, 320)),
    ],
)
def test_place_of_the_picture(size, expected):
    assert detector.place(*size) == expected


def test_big_picture_loses_pixels_and_margins_are_grey():
    image = np.zeros((640, 480, 3), np.uint8)
    image[::2, ::2] = 200  # the pixels that the board takes when it makes a picture half the size
    square = detector.fit(image, detector.place(480, 640))
    assert (square[:, 40:280] == 200).all()
    assert (square[:, :40] == 114).all() and (square[:, 280:] == 114).all()


def test_box_from_raw_numbers(model):
    # The cell 5, 7 of the grid with a step of 16: the centre is 5·16+8 = 88, 7·16+8 = 120.
    # Left 88−2·16, top 120−1·16−40 (the margin), right 88+3·16, bottom 120+2·16−40.
    model.answer = raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))
    [found] = Detector(model.path)(np.zeros((240, 320, 3), np.uint8))
    assert (found.name, found.box) == ("dog", (56, 64, 136, 112))
    assert found.score == pytest.approx(0.8)


def test_box_is_moved_back_to_a_tall_picture_and_cut_to_whole_pixels(model):
    model.answer = raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))
    [found] = Detector(model.path)(np.zeros((368, 276, 3), np.uint8))
    # The picture is 239×320 in the input. (56−40)·276/239 = 18.5, 104·368/320 = 119.6,
    # (136−40)·276/239 = 110.9, 152·368/320 = 174.8
    assert found.box == (18, 119, 110, 174)


def test_box_does_not_leave_the_picture(model):
    model.answer = raw((2, 9, 9, CAR, 0.9, 15, 15, 15, 15))
    [found] = Detector(model.path)(np.zeros((240, 320, 3), np.uint8))
    assert found.box == (0, 0, 319, 239)


def test_model_gets_rgb_from_zero_to_one(model):
    image = np.zeros((320, 320, 3), np.uint8)
    image[..., 0] = 255  # red
    Detector(model.path)(image)
    assert model.given.dtype == np.float32
    assert (model.given[0, 0] == 1).all() and (model.given[0, 1:] == 0).all()


def test_uncertain_box_is_dropped(model):
    model.answer = raw((1, 5, 5, CAT, 0.24, 2, 2, 2, 2), (1, 15, 15, CAT, 0.26, 2, 2, 2, 2))
    image = np.zeros((320, 320, 3), np.uint8)
    assert [round(d.score, 2) for d in Detector(model.path)(image)] == [0.26]
    assert not Detector(model.path, Settings(score=0.6))(image)


def test_repeat_is_removed_even_if_the_class_is_other():
    corners = np.array([[0, 0, 99, 99], [0, 0, 99, 89], [0, 0, 99, 59]])  # overlaps 0.9 and 0.6
    scores = np.array([0.5, 0.9, 0.8])
    assert detector.suppress(scores, corners, Settings()) == [1, 2]


def test_overlap_equal_to_the_limit_is_not_a_repeat():
    corners = np.array([[0, 0, 99, 99], [0, 0, 99, 69], [0, 0, 99, 70]])  # 0.7 and 0.71
    assert detector.suppress(np.array([0.9, 0.8, 0.7]), corners, Settings()) == [0, 1]


def test_no_more_than_ten_boxes(model):
    model.answer = raw(*[(1, n, n, PERSON, 0.3 + n / 100, 0, 0, 1, 1) for n in range(12)])
    found = Detector(model.path)(np.zeros((320, 320, 3), np.uint8))
    assert [round(d.score, 2) for d in found] == [round(0.41 - n / 100, 2) for n in range(10)]


def test_other_model_is_refused(model):
    model.outputs = [*detector.OUTPUTS[:5], "other"]
    with pytest.raises(RuntimeError, match=r"fake\.onnx: not the inputs and outputs"):
        Detector(model.path)


def test_run_saves_answers_and_conditions(model, tmp_path, monkeypatch):
    image = tmp_path / "7.jpg"
    cv2.imwrite(str(image), np.full((480, 640, 3), 90, np.uint8))
    monkeypatch.setattr(sets, "fetch", lambda name: {7: image})
    model.answer = raw((1, 5, 7, DOG, 0.8, 2, 1, 3, 2))
    folder = run.run(model.path, "smoke-v1", tmp_path / "runs")
    assert folder.name.endswith("_smoke-v1_fake")
    [line] = (folder / "predictions.jsonl").read_text().splitlines()
    assert json.loads(line) == {
        "id": 7,
        "width": 320,
        "height": 240,
        "detections": [{"class": "dog", "score": 0.8, "box": [56, 64, 136, 112]}],
    }
    conditions = json.loads((folder / "run.json").read_text())
    assert conditions["settings"] == {"score": 0.25, "overlap": 0.7, "boxes": 10}
    assert conditions["dataset"]["name"] == "smoke-v1"
    assert conditions["model"] == {
        "file": "fake.onnx",
        "sha256": "9372c470eeadd5ecd9c3c74c2b3cb633f8e2f2fad799250a0f70d652b6b825e4",
    }


def test_model_sees_the_picture_of_the_testcard(tmp_path):
    path = tmp_path / "red.jpg"
    cv2.imwrite(str(path), np.full((640, 480, 3), (0, 0, 255), np.uint8))
    image = run.shown(path)
    assert image.shape == (coco.VIEW[1], 276, 3)
    assert image[100, 100, 0] > 250 and image[100, 100, 2] < 5  # RGB: red comes first


def test_answers_keep_the_order_of_the_set(tmp_path, monkeypatch):
    files = {}
    for n in range(20):
        files[n] = tmp_path / f"{n}.jpg"
        cv2.imwrite(str(files[n]), np.full((240, 320, 3), n * 10, np.uint8))
    lines = run.predict(lambda i: [Detection("cat", i.mean() / 255, (0, 0, 1, 1))], files)
    assert [line["id"] for line in lines] == list(range(20))
    scores = [line["detections"][0]["score"] for line in lines]
    assert scores == sorted(scores)


def test_bad_model_file(tmp_path, capsys):
    bad = tmp_path / "bad.onnx"
    assert run.main(["--dataset", "smoke-v1", "--model", str(bad)]) == 1
    assert "bad.onnx" in capsys.readouterr().err
    bad.write_bytes(b"garbage")
    assert run.main(["--dataset", "smoke-v1", "--model", str(bad)]) == 1
    assert "bad.onnx: not a model" in capsys.readouterr().err
