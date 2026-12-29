"""Recall apart for conditions and sizes, and the comparison of a model with itself."""

import json
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from stand.common.results import read_metrics
from stand.detection import changes, conditions, metamorphic, metrics, run, sets
from stand.detection.detector import Detection
from stand.detection.metrics import Box, Object, Picture

PLAN = changes.read()
SMALL, MEDIUM, LARGE = (0, 0, 10, 10), (100, 0, 130, 30), (200, 0, 300, 100)


@pytest.mark.parametrize(
    ("box", "expected"),
    [
        ((0, 0, 15.9, 16), "small"),
        ((0, 0, 16, 16), "medium"),
        ((0, 0, 4, 64), "medium"),  # the area decides, not the longer side
        ((0, 0, 47, 48), "medium"),
        ((0, 0, 48, 48), "large"),
    ],
)
def test_size(box, expected):
    assert conditions.size(box, PLAN) == expected


def test_recall_by_size():
    objects = [Object("person", b) for b in (SMALL, MEDIUM, LARGE)] + [Object("dog", LARGE)]
    boxes = [Box("person", MEDIUM, 0.9), Box("car", SMALL, 0.8), Box("dog", LARGE, 0.7)]
    pictures = [Picture(1, objects, boxes), Picture(2, objects[:1], [Box("person", SMALL, 0.4)])]
    parts = conditions.by_size(pictures, PLAN)
    assert {name: (c.objects, c.found) for name, c in parts.items()} == {
        "small": (2, 1),
        "medium": (1, 1),
        "large": (1, 0),  # the dog is not counted: only people and cars
    }
    total = metrics.count(pictures, metrics.DECISIVE)
    assert sum(c.found for c in parts.values()) == total.found
    assert sum(c.objects for c in parts.values()) == total.objects


def test_lost_boxes():
    usual = [Picture(1, [], [Box("dog", LARGE, 0.9), Box("cat", SMALL, 0.6)])]
    same = metamorphic.compare("mirror", usual, usual, 0.5, 4)
    assert (same.sure, same.lost, same.passed) == (4, [], True)

    # The dog became uncertain, but it is still there. The cat became a dog: both are lost.
    changed = [Picture(1, [], [Box("dog", LARGE, 0.3), Box("dog", SMALL, 0.7)])]
    check = metamorphic.compare("mirror", usual, changed, 0.5, 4)
    assert check.sure == 3
    assert [(x["only_in"], x["class"]) for x in check.lost] == [("usual", "cat"), ("mirror", "dog")]
    assert check.lost_pct == pytest.approx(66.67, abs=0.01) and not check.passed


def test_uncertain_box_may_come_and_go():
    usual = [Picture(1, [], [Box("dog", LARGE, 0.9), Box("cat", SMALL, 0.49)])]
    changed = [Picture(1, [], [Box("dog", LARGE, 0.9)])]
    assert metamorphic.compare("darker", usual, changed, 0.5, 1).lost == []


def test_silent_model_is_not_a_stable_one():
    with pytest.raises(RuntimeError, match="not certain of a single box"):
        metamorphic.compare("mirror", [Picture(1, [], [])], [Picture(1, [], [])], 0.5, 4)


@pytest.fixture
def stand(tmp_path, monkeypatch):
    """Four pictures with a white person 40 px wide on black, and a model that finds what is white.

    ``blind``: the model does not see this share of the picture on the right.
    ``needs``: how bright an object must be to be seen.
    """
    fake = SimpleNamespace(blind=0.0, needs=30)
    places = [(20, 50), (150, 90), (200, 20), (260, 100)]

    def shown(path):
        image = np.zeros((213, 320, 3), np.uint8)
        x, y = places[int(path.name)]
        image[y : y + 80, x : x + 40] = 255
        return image

    class Detector:
        settings = SimpleNamespace()

        def __init__(self, path):
            pass

        def __call__(self, image):
            seen = image[: image.shape[0], : round(image.shape[1] * (1 - fake.blind)), 0]
            rows, columns = np.nonzero((seen > fake.needs) & (seen != changes.MARGIN))
            if not len(rows):
                return []
            box = (columns.min(), rows.min(), columns.max(), rows.max())
            return [Detection("person", 0.9, tuple(int(v) for v in box))]

    lists = tmp_path / "lists"
    lists.mkdir()
    samples = [
        {"id": n, "sha256": "", "width": 320, "height": 213, "boxes": [["person", x, y, 40, 80]]}
        for n, (x, y) in enumerate(places)
    ]
    (lists / "test-v1.jsonl").write_text("".join(json.dumps(s) + "\n" for s in samples))
    monkeypatch.setattr(sets, "LISTS", lists)
    monkeypatch.setattr(sets, "fetch", lambda name: {n: tmp_path / str(n) for n in range(4)})
    monkeypatch.setattr(run, "shown", shown)
    monkeypatch.setattr(run, "Detector", Detector)
    monkeypatch.setattr(run, "asdict", lambda settings: {})
    monkeypatch.setattr(changes, "read", lambda: replace(PLAN, dataset="test-v1"))
    monkeypatch.setattr(conditions, "RUNS", tmp_path / "conditions")
    monkeypatch.setattr(metamorphic, "RUNS", tmp_path / "metamorphic")
    fake.path, fake.out = tmp_path / "model.onnx", tmp_path
    fake.path.write_bytes(b"model")
    return fake


def values(folder):
    (path,) = folder.glob("*/metrics.jsonl")
    return {(m.scenario, m.metric): m.value for m in read_metrics(path)}


def test_conditions_from_start_to_end(stand, capsys):
    stand.needs = 100  # white becomes 71 in the dark, so nobody is seen there
    assert conditions.main(["--model", str(stand.path)]) == 0
    found = values(stand.out / "conditions")
    assert found["file_pc", "recall_pct"] == found["file_pc_large", "recall_pct"] == 100
    assert found["file_pc_blur", "recall_pct"] == found["file_pc_jpeg", "recall_pct"] == 100
    assert found["file_pc_dark", "recall_pct"] == found["file_pc_dark_large", "recall_pct"] == 0
    assert ("file_pc_small", "recall_pct") not in found  # there are no small objects here
    assert ("file_pc_dark", "precision_pct") not in found  # and not a single box in the dark
    (folder,) = (stand.out / "conditions").glob("*/*_dark")
    saved = json.loads((folder / "run.json").read_text())
    assert saved["scenario"] == "file_pc_dark"
    assert saved["change"] == {"name": "less_light", "light": 0.0625, "noise": 4}
    assert "-100.0" in capsys.readouterr().out


def test_steady_model_passes(stand, capsys):
    assert metamorphic.main(["--model", str(stand.path)]) == 0
    found = values(stand.out / "metamorphic")
    names = ("mirror", "darker", "brighter", "shift")
    assert found == {(f"file_pc_{n}", "lost_boxes_pct"): 0 for n in names}
    assert capsys.readouterr().out.count("PASS") == 4


def test_model_blind_on_one_side_is_found(stand, capsys):
    stand.blind = 0.2  # the last 64 px: the fourth person is there, in a mirror the first one
    assert metamorphic.main(["--model", str(stand.path)]) == 1
    out = capsys.readouterr().out
    assert out.count("FAIL") == 1 and out.count("PASS") == 3
    (path,) = (stand.out / "metamorphic").glob("*/lost.jsonl")
    lost = [json.loads(line) for line in path.read_text().splitlines()]
    assert {(x["change"], x["id"], x["only_in"]) for x in lost} == {
        ("mirror", 0, "usual"),
        ("mirror", 3, "mirror"),
    }


@pytest.mark.parametrize("program", [conditions, metamorphic])
def test_bad_model_file(program, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(program, "RUNS", tmp_path / "runs")
    bad = tmp_path / "bad.onnx"
    bad.write_bytes(b"not a model")
    assert program.main(["--model", str(bad)]) == 1
    assert "not a model" in capsys.readouterr().err
