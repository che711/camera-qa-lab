import hashlib
import json
import random
from pathlib import Path

import pytest
from pycocotools.coco import COCO
from pycocotools.cocoeval import COCOeval

from stand.common.results import read_metrics
from stand.detection import metrics, sets
from stand.detection.metrics import CLASSES, Box, Count, Object, Picture

PLACE = (0, 0, 100, 100)
OTHER = (200, 0, 300, 100)


def picture(objects, boxes, number=1):
    return Picture(number, [Object(*o) for o in objects], [Box(*b) for b in boxes])


@pytest.mark.parametrize(
    ("box", "expected"),
    [
        (PLACE, 1),
        ((50, 0, 150, 100), 1 / 3),  # common 5 000, covered together 10 000 + 10 000 − 5 000
        ((0, 0, 50, 100), 1 / 2),  # half of the object and nothing else
        ((0, 0, 200, 100), 1 / 2),  # the whole object and as much around it
        ((100, 0, 200, 100), 0),  # they only touch
        (OTHER, 0),
        ((30, 30, 30, 30), 0),  # a box without an area
    ],
)
def test_iou(box, expected):
    assert metrics.iou(PLACE, box) == pytest.approx(expected)
    assert metrics.iou(box, PLACE) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("objects", "boxes", "expected"),
    [
        ([("dog", PLACE)], [("dog", PLACE, 0.9)], Count(1, 1, 1)),
        ([("dog", PLACE)], [], Count(1, 0, 0)),
        ([], [("dog", PLACE, 0.9)], Count(0, 1, 0)),
        # The place is right, the class is not: both a miss and a false box.
        ([("dog", PLACE)], [("cat", PLACE, 0.9)], Count(1, 1, 0)),
        # Exactly 0.5 is enough, a bit less is not.
        ([("dog", PLACE)], [("dog", (0, 0, 50, 100), 0.9)], Count(1, 1, 1)),
        ([("dog", PLACE)], [("dog", (0, 0, 49, 100), 0.9)], Count(1, 1, 0)),
        # Two boxes for one object: the second one is false.
        ([("dog", PLACE)], [("dog", PLACE, 0.9), ("dog", PLACE, 0.8)], Count(1, 2, 1)),
        # One box for two objects: one of them is missed.
        ([("dog", PLACE), ("dog", PLACE)], [("dog", PLACE, 0.9)], Count(2, 1, 1)),
        ([("dog", PLACE), ("cat", OTHER)], [("cat", OTHER, 0.3)], Count(2, 1, 1)),
    ],
)
def test_rules_of_counting(objects, boxes, expected):
    assert metrics.count([picture(objects, boxes)], CLASSES) == expected


def test_most_certain_box_chooses_first():
    objects = [Object("car", PLACE), Object("car", (0, 0, 100, 60))]
    boxes = [Box("car", (0, 0, 100, 70), 0.4), Box("car", (0, 0, 100, 65), 0.9)]
    # Both boxes overlap the second object most. The certain one gets it, the other takes the first.
    assert metrics.match(boxes, objects, 0.5) == [0, 1]
    assert metrics.match(boxes[:1], objects, 0.5) == [1]


def test_shares_are_counted_over_all_pictures():
    # 1 of 1 and 1 of 3 are 2 of 4, not the average of 100 % and 33 %.
    one = picture([("car", PLACE)], [("car", PLACE, 0.9)])
    three = picture([("car", PLACE)] * 3, [("car", PLACE, 0.9), ("car", OTHER, 0.8)], 2)
    total = metrics.count([one, three], ["car"])
    assert total == Count(4, 3, 2)
    assert total.recall_pct == 50
    assert total.precision_pct == pytest.approx(66.67, abs=0.01)


def test_release_numbers_are_for_people_and_cars_only():
    pictures = [
        picture(
            [("person", PLACE), ("car", OTHER), ("cat", PLACE)],
            [("person", PLACE, 0.9), ("dog", PLACE, 0.8)],
        )
    ]
    assert metrics.measure(pictures) == {"recall_pct": 50, "precision_pct": 100}


def test_precision_of_a_silent_model_is_not_a_number():
    pictures = [picture([("person", PLACE)], [])]
    assert metrics.measure(pictures) == {"recall_pct": 0}
    numbers = metrics.details(pictures)
    assert numbers["classes"]["person"]["precision_pct"] is None
    assert "—" in metrics.table(pictures, numbers)


def test_false_alarms_are_of_all_four_classes():
    pictures = [picture([], [], n) for n in range(39)]
    pictures.append(picture([], [("cat", PLACE, 0.9), ("car", PLACE, 0.8)], 40))
    assert metrics.measure(pictures) == {"false_alarms_per_100_images": 5}
    numbers = metrics.details(pictures)
    assert numbers["classes"]["cat"] == {"boxes": 1, "false_alarms_per_100_images": 2.5}
    assert metrics.table(pictures, numbers).splitlines()[-1].split() == ["all", "2", "5.0"]


def test_ten_pictures_counted_by_hand():
    """Real answers of YOLO11n on offline-v1. A person counted them on a page with boxes only.

    Four of them were corrected after another look at the rules: 482917, 387383, 491366, 534270.
    """
    text = Path(__file__).with_name("data").joinpath("hand_count.jsonl").read_text(encoding="utf-8")
    samples = {s.id: s for s in sets.read("offline-v1")}
    by_hand, by_code = {}, {}
    for answer in map(json.loads, text.splitlines()):
        number = answer["id"]
        by_hand[number] = (answer["found"], answer["missed"], answer["false"])
        c = metrics.count([metrics.picture_of(samples[number], answer)], CLASSES)
        by_code[number] = (c.found, c.objects - c.found, c.boxes - c.found)
    assert len(by_hand) == 10
    assert by_code == by_hand


def test_average_precision_by_hand():
    # From the most certain box: hit, false, hit. Precision 1, 1/2, 2/3, recall 1/2, 1/2, 1.
    # Recall 0–50 % (51 points of 101) is had with precision 1, 51–100 % (50 points) with 2/3.
    objects = [("dog", PLACE), ("dog", OTHER)]
    boxes = [("dog", PLACE, 0.9), ("dog", PLACE, 0.8), ("dog", OTHER, 0.7)]
    expected = (51 * 1 + 50 * 2 / 3) / 101
    found = metrics.average_precision([picture(objects, boxes)], "dog", 0.5)
    assert found == pytest.approx(expected)


def by_pycocotools(pictures):
    """The same pictures counted by the official COCO program."""

    def bbox(o):
        left, top, right, bottom = o.box
        return {
            "category_id": CLASSES.index(o.name),
            "bbox": [left, top, right - left, bottom - top],
        }

    truth = [{"image_id": p.id, "iscrowd": 0, **bbox(o)} for p in pictures for o in p.objects]
    for n, line in enumerate(truth, 1):
        line |= {"id": n, "area": line["bbox"][2] * line["bbox"][3]}
    coco = COCO()
    coco.dataset = {
        "images": [{"id": p.id} for p in pictures],
        "categories": [{"id": n} for n in range(len(CLASSES))],
        "annotations": truth,
    }
    coco.createIndex()
    answers = [{"image_id": p.id, "score": b.score, **bbox(b)} for p in pictures for b in p.boxes]
    result = COCOeval(coco, coco.loadRes(answers), "bbox")
    result.evaluate()
    result.accumulate()
    result.summarize()
    return result


@pytest.mark.parametrize("seed", range(5))
def test_same_numbers_as_pycocotools(seed):
    """Real objects of smoke-v1 and boxes with mistakes of every kind around them."""
    chance = random.Random(seed)
    pictures = []
    for sample in sets.read("smoke-v1"):
        objects = [Object(c, (x, y, x + w, y + h)) for c, x, y, w, h in sample.boxes]
        boxes = []
        for o in objects:
            left, top, right, bottom = o.box
            for _ in range(chance.choice([0, 1, 1, 1, 2])):  # missed, found, found twice
                x, y = (chance.uniform(-0.3, 0.3) * side for side in (right - left, bottom - top))
                name = o.name if chance.random() < 0.8 else chance.choice(CLASSES)
                # Few different scores, so that many of them are equal.
                score = chance.randint(25, 45) / 50
                boxes.append(Box(name, (left + x, top + y, right + x / 2, bottom + y / 2), score))
        pictures.append(Picture(sample.id, objects, boxes))
    official = by_pycocotools(pictures)
    strict, half = official.stats[:2]
    assert 0.1 < strict < half < 0.9
    assert metrics.mean_average_precision(pictures) == pytest.approx(half, abs=1e-9)
    ours = metrics.mean_average_precision(pictures, overlaps=metrics.MAP_OVERLAPS)
    assert ours == pytest.approx(strict, abs=1e-9)
    recall = official.eval["recall"][0, :, 0, -1]  # IoU 0.5, every class, objects of any size
    for name, value in zip(CLASSES, recall, strict=True):
        assert metrics.count(pictures, [name]).recall_pct == pytest.approx(100 * value)


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A saved run on a set of one picture. Shown at half the width, a third of the height."""
    monkeypatch.setattr(sets, "LISTS", tmp_path)
    boxes = [["person", 100, 60, 200, 360], ["car", 400, 180, 100, 90]]
    line = {"id": 7, "sha256": "0" * 64, "width": 640, "height": 480, "boxes": boxes}
    sets.list_file("offline-v9").write_text(json.dumps(line) + "\n")
    run = tmp_path / "run"
    run.mkdir()
    conditions = {
        "run_id": "2026-12-28T16:34:27Z",
        "scenario": "file_pc",
        "model": {"file": "yolo.onnx", "sha256": "abcdef0123"},
        "dataset": {
            "name": "offline-v9",
            "sha256": hashlib.sha256(sets.list_file("offline-v9").read_bytes()).hexdigest(),
        },
    }
    (run / "run.json").write_text(json.dumps(conditions))
    detections = [
        {"class": "person", "score": 0.9, "box": [50, 20, 150, 140]},
        {"class": "skis", "score": 0.8, "box": [50, 20, 150, 140]},  # not our class
    ]
    answer = {"id": 7, "width": 320, "height": 160, "detections": detections}
    (run / "predictions.jsonl").write_text(json.dumps(answer) + "\n")
    return run


def test_objects_are_moved_to_the_shown_picture(folder):
    _, [loaded] = metrics.load(folder)
    assert loaded.objects == [
        Object("person", (50, 20, 150, 140)),
        Object("car", (200, 60, 250, 90)),
    ]
    assert loaded.boxes == [Box("person", (50, 20, 150, 140), 0.9)]


def test_counting_again_replaces_the_numbers(folder, capsys):
    assert metrics.main([str(folder)]) == 0
    assert metrics.main([str(folder)]) == 0
    saved = read_metrics(folder / "metrics.jsonl")
    assert [(m.metric, m.value) for m in saved] == [("recall_pct", 50), ("precision_pct", 100)]
    assert {(m.component, m.version, m.scenario, m.run_id) for m in saved} == {
        ("detection", "yolo-abcdef0", "file_pc", "2026-12-28T16:34:27Z")
    }
    assert "offline-v9, 1 pictures, yolo.onnx" in capsys.readouterr().out


def test_details_keep_every_class_and_map(folder):
    metrics.main([str(folder)])
    saved = json.loads((folder / "details.json").read_text())
    nothing = {"objects": 0, "boxes": 0, "found": 0, "recall_pct": None, "precision_pct": None}
    assert saved["classes"] == {
        "person": {"objects": 1, "boxes": 1, "found": 1, "recall_pct": 100, "precision_pct": 100},
        "car": {**nothing, "objects": 1, "recall_pct": 0},
        "dog": nothing,
        "cat": nothing,
    }
    assert (saved["map_50"], saved["map_50_95"]) == (0.5, 0.5)  # the average of 1 and 0


def test_changed_list_is_refused(folder, capsys):
    path = sets.list_file("offline-v9")
    path.write_text(path.read_text().replace("360", "300"))
    assert metrics.main([str(folder)]) == 1
    assert "made on another offline-v9" in capsys.readouterr().err
    assert not (folder / "metrics.jsonl").exists()


def test_missing_answer_is_refused(folder, capsys):
    (folder / "predictions.jsonl").write_text("")
    assert metrics.main([str(folder)]) == 1
    assert "the pictures are not those of offline-v9" in capsys.readouterr().err
